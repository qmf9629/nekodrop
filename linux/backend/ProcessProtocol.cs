// SPDX-License-Identifier: GPL-2.0-only
using System.Diagnostics;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace NekoDrop;

/// <summary>Linux workers keep the upstream JSON-lines protocol and run as the desktop user.</summary>
sealed class ProcessProtocol(string protocol, string script, Func<Settings, bool> enabled, string? pluginPackage = null) : IShareProtocol
{
    readonly object gate = new();
    Process? worker;
    string key = "";
    readonly HashSet<string> peers = [];
    readonly HashSet<string> transfers = [];
    bool looking;
    bool disposed;
    public event Action<JsonObject>? Event;
    public event Action<string>? Log;
    public static string Runtime => Environment.GetEnvironmentVariable("NEKODROP_RUNTIME") ?? Path.Combine(AppContext.BaseDirectory, "runtime");
    public static string Python => Environment.GetEnvironmentVariable("NEKODROP_PYTHON") ?? "python3";
    public static Readiness Detect(string relative) => File.Exists(Path.Combine(Runtime, relative))
        ? Readiness.Yes : Readiness.No("Missing Linux worker: " + relative + "; run scripts/build-linux.sh");

    public void Apply(Settings settings)
    {
        lock (gate)
        {
            if (disposed) return;
            var lan = protocol is "quickshare" or "huawei" || pluginPackage is not null ? LocalAddress() : null;
            var next = enabled(settings) ? JsonSerializer.Serialize(new {
                settings.DeviceName, settings.SaveFolder, Address = lan?.Address, Prefix = lan?.Prefix,
                PluginRevision = pluginPackage is not null ? LinuxPlugins.Revision(pluginPackage) : null,
                QuickShare = protocol == "quickshare" ? new { settings.QuickShareHotspot, settings.AwdlInterface } : null,
                AirDrop = protocol == "airdrop" ? new { settings.Ask, settings.Discoverable, settings.AwdlInterface,
                    settings.ServiceId, settings.MediaFormat, settings.AppleIdentity, settings.Receive,
                    IdentityRevision = IdentityRevision(settings.AppleIdentity) } : null }) : "";
            if (next == key && worker is { HasExited: false }) return;
            // Network/identity changes wait for in-flight transfers. Turning a
            // protocol off is still immediate and cancels those transfers.
            if (next.Length > 0 && transfers.Count > 0 && worker is { HasExited: false }) return;
            Stop();
            key = next;
            if (next.Length == 0) return;
            var start = new ProcessStartInfo(Python)
            {
                UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardInputEncoding = new UTF8Encoding(false), StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8, WorkingDirectory = Runtime,
            };
            foreach (var arg in new[] { "-u", Path.Combine(Runtime, script), "--name", settings.DeviceName })
                start.ArgumentList.Add(arg);
            start.ArgumentList.Add(protocol == "airdrop" ? "--outdir" : "--folder");
            start.ArgumentList.Add(settings.SaveFolder);
            start.Environment["NEKODROP_LANG"] = settings.Language.StartsWith("zh") ? "zh" : "en";
            start.Environment["PYTHONIOENCODING"] = "utf-8";
            if (pluginPackage is not null)
            {
                start.ArgumentList.Add("--package"); start.ArgumentList.Add(pluginPackage);
                if (lan is not null)
                {
                    start.ArgumentList.Add("--address"); start.ArgumentList.Add(lan.Value.Address);
                    start.ArgumentList.Add("--prefix"); start.ArgumentList.Add(lan.Value.Prefix.ToString());
                }
            }
            else if (protocol == "airdrop")
            {
                start.ArgumentList.Add("--iface"); start.ArgumentList.Add(settings.AwdlInterface);
                start.Environment["NEKODROP_SERVICE_ID"] = settings.ServiceId;
                start.Environment["NEKODROP_DISCOVERABLE"] = settings.Discoverable ? "1" : "0";
                if (settings.MediaFormat == "original") start.Environment["NEKODROP_MEDIA_MODE"] = "original";
                if (settings.AppleIdentity.Length > 0)
                {
                    start.Environment["NEKODROP_IDENTITY"] = settings.AppleIdentity;
                    start.Environment["NEKODROP_RECEIVE"] = settings.Receive;
                }
            }
            else if (protocol is "quickshare" or "huawei")
            {
                if (lan is null && protocol == "huawei")
                {
                    State(false, "No LAN address with a default gateway");
                    return;
                }
                if (lan is not null)
                {
                    start.ArgumentList.Add("--address"); start.ArgumentList.Add(lan.Value.Address);
                }
                if (protocol == "quickshare")
                {
                    start.Environment["NEKODROP_AWDL_INTERFACE"] = settings.AwdlInterface;
                    if (settings.QuickShareHotspot) start.ArgumentList.Add("--hotspot");
                }
                if (protocol == "huawei")
                {
                    start.ArgumentList.Add("--prefix"); start.ArgumentList.Add(lan!.Value.Prefix.ToString());
                }
            }
            try
            {
                var process = Process.Start(start) ?? throw new IOException("Worker did not start");
                worker = process;
                process.OutputDataReceived += (_, e) =>
                {
                    if (string.IsNullOrWhiteSpace(e.Data)) return;
                    try
                    {
                        if (JsonNode.Parse(e.Data) is JsonObject obj)
                        {
                            lock (gate)
                            {
                                if (!ReferenceEquals(worker, process)) return;
                                if ((string?)obj["id"] is { } id)
                                {
                                    switch ((string?)obj["event"])
                                    {
                                        case "peer": peers.Add(id); break;
                                        case "peer_gone": peers.Remove(id); break;
                                        case "asked" or "incoming": transfers.Add(id); break;
                                        case "stored" or "lost": transfers.Remove(id); break;
                                        case "send":
                                            if ((string?)obj["state"] is "sent" or "failed" or "declined" or "cancelled") transfers.Remove(id);
                                            else transfers.Add(id);
                                            break;
                                    }
                                }
                            }
                            obj["protocol"] = protocol;
                            if ((string?)obj["event"] is "ready" or "settings") obj["event"] = "worker_" + (string)obj["event"]!;
                            Event?.Invoke(obj);
                        }
                    }
                    catch (JsonException) { Log?.Invoke(protocol + ": " + e.Data); }
                };
                process.ErrorDataReceived += (_, e) => { if (e.Data is not null) Log?.Invoke(protocol + ": " + e.Data); };
                process.EnableRaisingEvents = true;
                process.Exited += (_, _) =>
                {
                    lock (gate) if (!ReferenceEquals(worker, process)) return;
                    State(false, "Worker exited (" + process.ExitCode + ")");
                };
                process.BeginOutputReadLine(); process.BeginErrorReadLine();
                Post(new JsonObject { ["do"] = "look", ["on"] = looking });
                Post(new JsonObject { ["do"] = "set", ["name"] = settings.DeviceName,
                    ["folder"] = settings.SaveFolder, ["ask"] = settings.Ask, ["discoverable"] = settings.Discoverable });
                State(true, "Worker started");
            }
            catch (Exception error) when (error is IOException or System.ComponentModel.Win32Exception)
            {
                State(false, error.Message);
            }
        }
    }

    void State(bool running, string detail) => Event?.Invoke(new JsonObject {
        ["event"] = "protocol_state", ["protocol"] = protocol, ["running"] = running, ["detail"] = detail });
    void Post(JsonObject command)
    {
        lock (gate)
        {
            if (worker is not { HasExited: false } process) return;
            try { process.StandardInput.WriteLine(command.ToJsonString()); process.StandardInput.Flush(); }
            catch (Exception error) when (error is IOException or InvalidOperationException) { Log?.Invoke(error.Message); }
        }
    }
    public void Look(bool on) { looking = on; Post(new JsonObject { ["do"] = "look", ["on"] = on }); }
    static string IdentityRevision(string folder)
    {
        if (folder.Length == 0) return "";
        return string.Join(":", new[] { "certificate.der", "validation_record.cms", "contact_hashes.txt", "hashes.txt" }
            .Select(name => File.GetLastWriteTimeUtc(Path.Combine(folder, name)).Ticks));
    }
    public void Answer(string id, bool accept) => Post(new JsonObject { ["do"] = "answer", ["id"] = id, ["accept"] = accept });
    public void Cancel(string id) => Post(new JsonObject { ["do"] = "cancel", ["id"] = id });
    public void PluginReply(JsonObject command) { if (pluginPackage is not null) Post(command); }
    public void SendFiles(string id, string peer, IReadOnlyList<string> files) => Send(id, new JsonObject {
        ["do"] = "send", ["id"] = id, ["peer"] = peer, ["files"] = new JsonArray(files.Select(f => (JsonNode?)JsonValue.Create(f)).ToArray()) });
    public void SendUrls(string id, string peer, IReadOnlyList<string> urls) => Send(id, new JsonObject {
        ["do"] = "send", ["id"] = id, ["peer"] = peer, ["urls"] = new JsonArray(urls.Select(f => (JsonNode?)JsonValue.Create(f)).ToArray()) });
    void Send(string id, JsonObject command)
    {
        lock (gate)
        {
            if (worker is not { HasExited: false })
            {
                Event?.Invoke(new JsonObject { ["event"] = "send", ["id"] = id, ["state"] = "failed", ["reason"] = "Worker is unavailable" });
                return;
            }
            transfers.Add(id);
            Post(command);
        }
    }
    void Stop()
    {
        var process = worker;
        worker = null;
        foreach (var peer in peers) Event?.Invoke(new JsonObject { ["event"] = "peer_gone", ["id"] = peer });
        peers.Clear();
        foreach (var id in transfers)
            Event?.Invoke(new JsonObject { ["event"] = "send", ["id"] = id, ["state"] = "failed", ["reason"] = "Protocol worker stopped" });
        transfers.Clear();
        if (process is null) return;
        try
        {
            if (!process.HasExited)
            {
                process.StandardInput.WriteLine("{\"do\":\"quit\"}"); process.StandardInput.Flush();
                if (!process.WaitForExit(2500)) process.Kill(entireProcessTree: true);
                process.WaitForExit(2500);
            }
        }
        catch (Exception error) when (error is IOException or InvalidOperationException) { Log?.Invoke(error.Message); }
        finally { process.Dispose(); }
    }
    public void Dispose() { lock (gate) { disposed = true; Stop(); } }

    static (string Address, int Prefix)? LocalAddress() => NetworkInterface.GetAllNetworkInterfaces()
        .Where(n => n.OperationalStatus == OperationalStatus.Up && n.NetworkInterfaceType != NetworkInterfaceType.Loopback)
        .Select(n => n.GetIPProperties())
        .Where(p => p.GatewayAddresses.Any(g => g.Address.AddressFamily == AddressFamily.InterNetwork))
        .SelectMany(p => p.UnicastAddresses)
        .Where(a => a.Address.AddressFamily == AddressFamily.InterNetwork && !System.Net.IPAddress.IsLoopback(a.Address))
        .Select(a => ((string Address, int Prefix)?)(a.Address.ToString(), a.PrefixLength)).FirstOrDefault();
}
