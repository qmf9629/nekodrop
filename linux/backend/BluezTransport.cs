// SPDX-License-Identifier: GPL-2.0-only
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Text;
using System.Text.Json.Nodes;

namespace NekoDrop.LinuxBluetooth;

/// <summary>One user-session BlueZ connection. RPC replies and GATT callbacks use separate tasks to avoid deadlocks.</summary>
sealed class BluezTransport : IDisposable
{
    static readonly Lazy<BluezTransport> instance = new(() => new());
    public static BluezTransport Instance => instance.Value;
    Process? process;
    Process? lostProcess;
    long generation;
    bool disposed;
    readonly object writeGate = new();
    readonly ConcurrentDictionary<long, TaskCompletionSource<JsonObject>> pending = new();
    long sequence;
    public event Action<JsonObject>? Signal;

    BluezTransport() { }

    Process EnsureStarted()
    {
        if (disposed) throw new ObjectDisposedException(nameof(BluezTransport));
        if (process is { HasExited: false }) return process;
        if (process is not null) Lost(process);
        process?.Dispose();
        var start = new ProcessStartInfo(ProcessProtocol.Python)
        {
            UseShellExecute = false, RedirectStandardInput = true, RedirectStandardOutput = true,
            RedirectStandardError = true, StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
        };
        start.ArgumentList.Add("-u");
        start.ArgumentList.Add(Path.Combine(ProcessProtocol.Runtime, "bluetooth", "bluez-worker.py"));
        var next = Process.Start(start) ?? throw new IOException("Could not start BlueZ worker");
        var currentGeneration = ++generation;
        process = next;
        next.OutputDataReceived += (_, e) =>
        {
            if (e.Data is null) return;
            try
            {
                if (JsonNode.Parse(e.Data) is not JsonObject obj) return;
                lock (writeGate) if (!ReferenceEquals(process, next) || disposed) return;
                obj["transport_generation"] = currentGeneration;
                if ((long?)obj["id"] is { } id && pending.TryRemove(id, out var completion))
                {
                    if ((string?)obj["error"] is { } error) completion.TrySetException(new IOException(error));
                    else completion.TrySetResult(obj);
                }
                else _ = Task.Run(() => Signal?.Invoke(obj));
            }
            catch (System.Text.Json.JsonException) { }
        };
        next.ErrorDataReceived += (_, e) => { if (e.Data is not null) Console.Error.WriteLine("bluez: " + e.Data); };
        next.Exited += (_, _) =>
        {
            lock (writeGate)
            {
                if (!ReferenceEquals(process, next) || disposed) return;
                Lost(next);
            }
        };
        next.EnableRaisingEvents = true;
        next.BeginOutputReadLine(); next.BeginErrorReadLine();
        return next;
    }

    void Lost(Process exited)
    {
        if (ReferenceEquals(lostProcess, exited)) return;
        lostProcess = exited;
        foreach (var (id, completion) in pending)
            if (pending.TryRemove(id, out _)) completion.TrySetException(new IOException("BlueZ worker exited"));
        // Capture the old generation's listeners before starting its replacement.
        // A partially written GATT operation must fail, never be replayed.
        var listeners = Signal;
        var exitedGeneration = generation;
        _ = Task.Run(() => listeners?.Invoke(new() { ["event"] = "transport_lost", ["transport_generation"] = exitedGeneration }));
    }

    public async Task<JsonObject> Call(string method, JsonObject? fields = null, long? expectedGeneration = null)
    {
        var id = Interlocked.Increment(ref sequence);
        var completion = new TaskCompletionSource<JsonObject>(TaskCreationOptions.RunContinuationsAsynchronously);
        try
        {
            var command = fields ?? new JsonObject(); command["id"] = id; command["method"] = method;
            lock (writeGate)
            {
                if (expectedGeneration is { } expected &&
                    (expected != generation || process is not { HasExited: false }))
                    throw new IOException("Bluetooth operation belongs to a lost connection");
                var current = EnsureStarted();
                pending[id] = completion;
                current.StandardInput.WriteLine(command.ToJsonString()); current.StandardInput.Flush();
            }
            return await completion.Task.WaitAsync(TimeSpan.FromSeconds(25));
        }
        finally { pending.TryRemove(id, out _); }
    }
    public void Dispose()
    {
        lock (writeGate)
        {
            if (disposed) return;
            disposed = true;
            foreach (var (id, completion) in pending)
                if (pending.TryRemove(id, out _)) completion.TrySetException(new ObjectDisposedException(nameof(BluezTransport)));
            if (process is null) return;
            try
            {
                process.StandardInput.Close();
                if (!process.WaitForExit(2000)) process.Kill(entireProcessTree: true);
            }
            catch (Exception error) when (error is InvalidOperationException or IOException) { }
            process.Dispose();
        }
    }
    public static void Shutdown() { if (instance.IsValueCreated) instance.Value.Dispose(); }
}

sealed record IBuffer(byte[] Bytes) { public int Length => Bytes.Length; }
sealed class DataWriter
{
    byte[] bytes = [];
    public void WriteBytes(byte[] value) => bytes = value;
    public IBuffer DetachBuffer() => new(bytes);
}
sealed class DataReader(IBuffer value)
{
    public static DataReader FromBuffer(IBuffer value) => new(value);
    public void ReadBytes(byte[] target) => value.Bytes.CopyTo(target, 0);
}
enum BluetoothCacheMode { Uncached }
enum BluetoothError { Success, OtherError }
enum GattCommunicationStatus { Success, Unreachable, ProtocolError }
enum GattProtectionLevel { Plain }
enum GattWriteOption { WriteWithResponse, WriteWithoutResponse }
enum GattServiceProviderAdvertisementStatus { Created, Started, Stopped, Aborted }
[Flags] enum GattCharacteristicProperties { None = 0, Read = 1, Write = 2, WriteWithoutResponse = 4, Notify = 8 }
static class GattProtocolError { public const byte InvalidOffset = 7; }
static class TaskCompatibility { public static Task<T> AsTask<T>(this Task<T> task) => task; }

sealed class BluetoothAdapter
{
    public bool IsLowEnergySupported { get; init; }
    public bool IsPeripheralRoleSupported { get; init; }
    public bool IsExtendedAdvertisingSupported { get; init; }
    public int MaxAdvertisementDataLength { get; init; } = 31;
    public static async Task<BluetoothAdapter?> GetDefaultAsync()
    {
        var reply = await BluezTransport.Instance.Call("adapter");
        return (bool?)reply["available"] == true ? new() {
            IsLowEnergySupported = true, IsPeripheralRoleSupported = (bool?)reply["peripheral"] == true,
            IsExtendedAdvertisingSupported = (bool?)reply["extended"] == true } : null;
    }
}
enum BluetoothLEScanningMode { Active }
sealed record ManufacturerData(ushort CompanyId, IBuffer Data);
sealed record AdvertisementSection(IBuffer Data);
sealed class BluetoothLEAdvertisement
{
    public string LocalName { get; init; } = "";
    public List<Guid> ServiceUuids { get; init; } = [];
    public List<ManufacturerData> ManufacturerData { get; init; } = [];
    public List<AdvertisementSection> Sections { get; init; } = [];
    public IEnumerable<AdvertisementSection> GetSectionsByType(byte type) => type == 0x16 ? Sections : [];
}
sealed class BluetoothLEAdvertisementReceivedEventArgs
{
    public ulong BluetoothAddress { get; init; }
    public short RawSignalStrengthInDBm { get; init; }
    public string AdvertisementType => "BlueZ";
    public required BluetoothLEAdvertisement Advertisement { get; init; }
}
sealed record BluetoothLEAdvertisementWatcherStoppedEventArgs(string Error);
sealed class BluetoothLEAdvertisementWatcher
{
    readonly string id = Guid.NewGuid().ToString("N");
    long generation;
    public BluetoothLEScanningMode ScanningMode { get; init; }
    public bool AllowExtendedAdvertisements { get; init; }
    public event Action<BluetoothLEAdvertisementWatcher, BluetoothLEAdvertisementReceivedEventArgs>? Received;
    public event Action<BluetoothLEAdvertisementWatcher, BluetoothLEAdvertisementWatcherStoppedEventArgs>? Stopped;
    public void Start()
    {
        BluezTransport.Instance.Signal += OnSignal;
        try { generation = (long)BluezTransport.Instance.Call("scan_start", new() { ["watcher"] = id }).GetAwaiter().GetResult()["transport_generation"]!; }
        catch { BluezTransport.Instance.Signal -= OnSignal; throw; }
    }
    public void Stop()
    {
        BluezTransport.Instance.Signal -= OnSignal;
        try { BluezTransport.Instance.Call("scan_stop", new() { ["watcher"] = id }, generation).GetAwaiter().GetResult(); }
        finally { Stopped?.Invoke(this, new("Stopped")); }
    }
    void OnSignal(JsonObject obj)
    {
        if (generation != 0 && (long?)obj["transport_generation"] != generation) return;
        if ((string?)obj["event"] == "transport_lost")
        {
            BluezTransport.Instance.Signal -= OnSignal;
            Stopped?.Invoke(this, new("BlueZ connection lost"));
            return;
        }
        if ((string?)obj["event"] != "advertisement") return;
        try
        {
            var services = (obj["service_data"] as JsonObject) ?? [];
            var sections = new List<AdvertisementSection>();
            foreach (var entry in services)
            {
                var uuid = Guid.Parse(entry.Key).ToString();
                if (!uuid.EndsWith("-0000-1000-8000-00805f9b34fb")) continue;
                var shortId = Convert.ToUInt16(uuid[4..8], 16);
                sections.Add(new(new([(byte)shortId, (byte)(shortId >> 8), .. Convert.FromBase64String((string)entry.Value!)])));
            }
            var manufacturer = ((obj["manufacturer_data"] as JsonObject) ?? []).Select(entry =>
                new ManufacturerData(ushort.Parse(entry.Key), new(Convert.FromBase64String((string)entry.Value!)))).ToList();
            Received?.Invoke(this, new() {
                BluetoothAddress = Convert.ToUInt64(((string)obj["address"]!).Replace(":", ""), 16),
                RawSignalStrengthInDBm = (short)((int?)obj["rssi"] ?? -127),
                Advertisement = new() { LocalName = (string?)obj["name"] ?? "", Sections = sections,
                    ManufacturerData = manufacturer, ServiceUuids = ((obj["uuids"] as JsonArray) ?? []).Select(x => Guid.Parse((string)x!)).ToList() } });
        }
        catch (Exception error) when (error is FormatException or ArgumentException) { }
    }
}

sealed class BluetoothLEDevice(string address, long generation) : IDisposable
{
    public string BluetoothDeviceId => address;
    public string Name { get; private init; } = "";
    public static async Task<BluetoothLEDevice?> FromBluetoothAddressAsync(ulong value)
    {
        var hex = value.ToString("X12");
        var address = string.Join(':', Enumerable.Range(0, 6).Select(i => hex.Substring(i * 2, 2)));
        var reply = await BluezTransport.Instance.Call("connect", new() { ["address"] = address });
        return new(address, (long)reply["transport_generation"]!) { Name = (string?)reply["name"] ?? "" };
    }
    public async Task<GattDeviceServicesResult> GetGattServicesAsync(BluetoothCacheMode mode)
    {
        var reply = await BluezTransport.Instance.Call("services", new() { ["address"] = address }, generation);
        return new(GattCommunicationStatus.Success, ((reply["services"] as JsonArray) ?? []).Select(x =>
            new GattDeviceService(address, Guid.Parse((string)x!["uuid"]!), (x["chars"] as JsonArray) ?? [], generation)).ToList());
    }
    public async Task<GattDeviceServicesResult> GetGattServicesForUuidAsync(Guid uuid, BluetoothCacheMode mode)
    {
        var result = await GetGattServicesAsync(mode);
        return result with { Services = result.Services.Where(s => s.Uuid == uuid).ToList() };
    }
    public void Dispose()
    {
        try { BluezTransport.Instance.Call("disconnect", new() { ["address"] = address }, generation).GetAwaiter().GetResult(); }
        catch (IOException) { }
    }
}
sealed record GattDeviceServicesResult(GattCommunicationStatus Status, List<GattDeviceService> Services);
sealed class GattDeviceService(string address, Guid uuid, JsonArray chars, long generation)
{
    public Guid Uuid => uuid;
    public Task<GattCharacteristicsResult> GetCharacteristicsAsync(BluetoothCacheMode mode) => Task.FromResult(
        new GattCharacteristicsResult(GattCommunicationStatus.Success, chars.Select(x =>
            new GattCharacteristic(address, Guid.Parse((string)x!["uuid"]!), (string?)x["properties"] ?? "", generation)).ToList()));
    public async Task<GattCharacteristicsResult> GetCharacteristicsForUuidAsync(Guid uuid, BluetoothCacheMode mode)
    {
        var result = await GetCharacteristicsAsync(mode);
        return result with { Characteristics = result.Characteristics.Where(c => c.Uuid == uuid).ToList() };
    }
}
sealed record GattCharacteristicsResult(GattCommunicationStatus Status, List<GattCharacteristic> Characteristics);
sealed record GattReadResult(GattCommunicationStatus Status, IBuffer Value);
sealed class GattCharacteristic(string address, Guid uuid, string properties, long generation)
{
    public Guid Uuid => uuid;
    public string CharacteristicProperties => properties;
    public async Task<GattReadResult> ReadValueAsync(BluetoothCacheMode mode)
    {
        var reply = await BluezTransport.Instance.Call("read", new() { ["address"] = address, ["uuid"] = uuid.ToString() }, generation);
        return new(GattCommunicationStatus.Success, new(Convert.FromBase64String((string)reply["value"]!)));
    }
    public async Task<GattCommunicationStatus> WriteValueAsync(IBuffer value, GattWriteOption option)
    {
        await BluezTransport.Instance.Call("write", new() { ["address"] = address, ["uuid"] = uuid.ToString(),
            ["value"] = Convert.ToBase64String(value.Bytes), ["response"] = option == GattWriteOption.WriteWithResponse }, generation);
        return GattCommunicationStatus.Success;
    }
}
sealed class GattSession : IDisposable
{
    // Bleak's connected client retains the connection until BluetoothLEDevice.Dispose.
    public bool MaintainConnection { get; set; }
    public static Task<GattSession> FromDeviceIdAsync(string id) => Task.FromResult(new GattSession());
    public void Dispose() { }
}
sealed class GattLocalCharacteristicParameters
{
    public GattCharacteristicProperties CharacteristicProperties { get; init; }
    public GattProtectionLevel ReadProtectionLevel { get; init; }
    public GattProtectionLevel WriteProtectionLevel { get; init; }
}
sealed class GattServiceProviderAdvertisingParameters
{
    public bool IsConnectable { get; init; }
    public bool IsDiscoverable { get; init; }
    public string? LocalName { get; init; }
}
sealed record GattServiceProviderResult(BluetoothError Error, GattServiceProvider ServiceProvider);
sealed record GattLocalCharacteristicResult(GattLocalCharacteristic Characteristic);
sealed record GattAdvertisementStatusChangedEventArgs(GattServiceProviderAdvertisementStatus Status, BluetoothError Error);
sealed class GattServiceProvider(Guid uuid, long generation)
{
    public GattLocalService Service { get; } = new(uuid, generation);
    public GattServiceProviderAdvertisementStatus AdvertisementStatus { get; private set; }
    public event Action<GattServiceProvider, GattAdvertisementStatusChangedEventArgs>? AdvertisementStatusChanged;
    public static async Task<GattServiceProviderResult> CreateAsync(Guid uuid)
    {
        var reply = await BluezTransport.Instance.Call("create_service", new() { ["uuid"] = uuid.ToString() });
        return new(BluetoothError.Success, new(uuid, (long)reply["transport_generation"]!));
    }
    void OnSignal(JsonObject obj)
    {
        if ((long?)obj["transport_generation"] != generation || (string?)obj["event"] != "transport_lost" ||
            AdvertisementStatus == GattServiceProviderAdvertisementStatus.Stopped) return;
        AdvertisementStatus = GattServiceProviderAdvertisementStatus.Aborted;
        AdvertisementStatusChanged?.Invoke(this, new(AdvertisementStatus, BluetoothError.OtherError));
    }
    public void StartAdvertising(GattServiceProviderAdvertisingParameters options)
    {
        BluezTransport.Instance.Signal -= OnSignal;
        BluezTransport.Instance.Signal += OnSignal;
        try
        {
            var args = new JsonObject
            {
                ["uuid"] = uuid.ToString(),
                ["discoverable"] = options.IsDiscoverable,
            };
            if (!string.IsNullOrWhiteSpace(options.LocalName)) args["local_name"] = options.LocalName;
            BluezTransport.Instance.Call("advertise", args, generation).GetAwaiter().GetResult();
            AdvertisementStatus = GattServiceProviderAdvertisementStatus.Started;
        }
        catch
        {
            AdvertisementStatus = GattServiceProviderAdvertisementStatus.Aborted;
            AdvertisementStatusChanged?.Invoke(this, new(AdvertisementStatus, BluetoothError.OtherError));
            throw;
        }
    }
    public void StopAdvertising()
    {
        BluezTransport.Instance.Signal -= OnSignal;
        try { BluezTransport.Instance.Call("stop_service", new() { ["uuid"] = uuid.ToString() }, generation).GetAwaiter().GetResult(); }
        finally { Service.Dispose(); AdvertisementStatus = GattServiceProviderAdvertisementStatus.Stopped; }
    }
}
sealed class GattLocalService(Guid uuid, long generation) : IDisposable
{
    readonly List<GattLocalCharacteristic> chars = [];
    public async Task<GattLocalCharacteristicResult> CreateCharacteristicAsync(Guid id, GattLocalCharacteristicParameters options)
    {
        var flags = new JsonArray();
        if (options.CharacteristicProperties.HasFlag(GattCharacteristicProperties.Read)) flags.Add("read");
        if (options.CharacteristicProperties.HasFlag(GattCharacteristicProperties.Write)) flags.Add("write");
        if (options.CharacteristicProperties.HasFlag(GattCharacteristicProperties.WriteWithoutResponse)) flags.Add("write-without-response");
        if (options.CharacteristicProperties.HasFlag(GattCharacteristicProperties.Notify)) flags.Add("notify");
        await BluezTransport.Instance.Call("create_characteristic", new() { ["service"] = uuid.ToString(), ["uuid"] = id.ToString(), ["flags"] = flags }, generation);
        var characteristic = new GattLocalCharacteristic(id, generation); chars.Add(characteristic);
        return new(characteristic);
    }
    public void Dispose() { foreach (var c in chars) c.Dispose(); chars.Clear(); }
}
sealed class GattLocalCharacteristic : IDisposable
{
    readonly Guid uuid;
    readonly long generation;
    public List<object> SubscribedClients { get; } = [];
    public event Action<GattLocalCharacteristic, GattReadRequestedEventArgs>? ReadRequested;
    public event Action<GattLocalCharacteristic, GattWriteRequestedEventArgs>? WriteRequested;
    public event Action<GattLocalCharacteristic, object>? SubscribedClientsChanged;
    public GattLocalCharacteristic(Guid uuid, long generation) { this.uuid = uuid; this.generation = generation; BluezTransport.Instance.Signal += OnSignal; }
    void OnSignal(JsonObject obj)
    {
        if ((string?)obj["uuid"] != uuid.ToString() || (long?)obj["transport_generation"] != generation) return;
        switch ((string?)obj["event"])
        {
            case "read": ReadRequested?.Invoke(this, new(new((long)obj["request"]!, (uint?)obj["offset"] ?? 0, generation))); break;
            case "write": WriteRequested?.Invoke(this, new(new((long)obj["request"]!,
                new(Convert.FromBase64String((string)obj["value"]!)), (bool?)obj["response"] != false, generation))); break;
            case "subscribed":
                SubscribedClients.Clear(); if ((bool?)obj["on"] == true) SubscribedClients.Add(new());
                SubscribedClientsChanged?.Invoke(this, EventArgs.Empty); break;
        }
    }
    public Task NotifyValueAsync(IBuffer value) => BluezTransport.Instance.Call("notify", new() {
        ["uuid"] = uuid.ToString(), ["value"] = Convert.ToBase64String(value.Bytes) }, generation);
    public void Dispose() => BluezTransport.Instance.Signal -= OnSignal;
}
sealed class Deferral(Action? complete = null) { public void Complete() => complete?.Invoke(); }
sealed class GattReadRequestedEventArgs(GattReadRequest request)
{
    public Deferral GetDeferral() => new();
    public Task<GattReadRequest?> GetRequestAsync() => Task.FromResult<GattReadRequest?>(request);
}
sealed class GattReadRequest(long request, uint offset, long generation)
{
    public uint Offset => offset;
    public void RespondWithValue(IBuffer value) => BluezTransport.Instance.Call("request_response", new() {
        ["request"] = request, ["value"] = Convert.ToBase64String(value.Bytes) }, generation).GetAwaiter().GetResult();
    public void RespondWithProtocolError(byte error) => BluezTransport.Instance.Call("request_response", new() {
        ["request"] = request, ["error"] = (int)error }, generation).GetAwaiter().GetResult();
}
sealed class GattWriteRequestedEventArgs(GattWriteRequest request)
{
    public Deferral GetDeferral() => new(request.Respond);
    public Task<GattWriteRequest?> GetRequestAsync() => Task.FromResult<GattWriteRequest?>(request);
}
sealed class GattWriteRequest(long request, IBuffer value, bool response, long generation)
{
    int answered;
    public IBuffer Value => value;
    public GattWriteOption Option => response ? GattWriteOption.WriteWithResponse : GattWriteOption.WriteWithoutResponse;
    public void Respond()
    {
        if (Interlocked.Exchange(ref answered, 1) == 0)
        {
            try { BluezTransport.Instance.Call("request_response", new() { ["request"] = request }, generation).GetAwaiter().GetResult(); }
            // A WinRT-style deferral may complete in an async-void finally
            // after its peer/worker disappeared. That acknowledgement cannot
            // be delivered or retried, and must not terminate the backend.
            catch (Exception error) when (error is IOException or TimeoutException or ObjectDisposedException) { }
        }
    }
}
