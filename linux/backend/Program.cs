// SPDX-License-Identifier: GPL-2.0-only
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace NekoDrop;

static class Program
{
    static readonly object outputGate = new();
    static void Emit(JsonObject obj)
    {
        lock (outputGate) Console.WriteLine(obj.ToJsonString());
    }
    static void Log(string message) { lock (outputGate) Console.Error.WriteLine(message); }

    public static async Task<int> Main(string[] args)
    {
        Console.InputEncoding = Encoding.UTF8;
        Console.OutputEncoding = new UTF8Encoding(false);
        if (args.FirstOrDefault() == "--network-info")
        {
            var lan = LinuxNetwork.LocalCandidate();
            Console.WriteLine(JsonSerializer.Serialize(new { address = lan?.Address, prefix = lan?.Prefix,
                name = lan?.Interface, physical = lan?.Physical ?? false, default_route = lan is { Metric: < long.MaxValue } }));
            return 0;
        }
        if (args.FirstOrDefault() == "--read-received-text")
        {
            var line = await Console.In.ReadLineAsync();
            if (line is null || line.Length > 1024 * 1024) return 1;
            try
            {
                var paths = JsonSerializer.Deserialize<string[]>(line);
                if (paths is null || paths.Length > 1000 || paths.Any(p => !Path.IsPathRooted(p))) return 1;
                Console.WriteLine(JsonSerializer.Serialize(new { text = ReceivedText.TryReadBatch(paths) }));
                return 0;
            }
            catch (Exception e) when (e is JsonException or ArgumentException) { return 1; }
        }
        if (args.FirstOrDefault() is "--plugin-manifest" or "--store-list" or "--store-verify")
            return await PluginCommands.Run(args[0]);
        if (args.Contains("--selftest"))
        {
            int result = await LocalSendCancelSelfTest.RunAsync();
            result |= LinuxReceivePolicy.SelfTest();
            result |= LinuxNetwork.SelfTest();
            result |= XiaomiLyraProtocolSelfTest.Run();
            result |= XiaomiLyraIdentitySelfTest.Run();
            result |= await XiaomiShareSelfTest.RunAsync();
            var mta = await MtaReceiveSelfTest.RunAsync();
            result |= mta;
            if (mta == 0) Console.WriteLine("PASS MTA streaming, cancellation, same-name directory, atomic concurrent publication and thumbnail validation");
            result |= await MtaTransportSelfTest.RunAsync();
            return result;
        }
        Settings settings;
        try { settings = Settings.Load(); settings.Validate(); }
        catch (Exception e) when (e is JsonException or IOException or ArgumentException)
        {
            Emit(new JsonObject { ["event"] = "fatal", ["detail"] = "Cannot load settings: " + e.Message });
            return 1;
        }
        Directory.CreateDirectory(settings.SaveFolder);
        if (args.Contains("--offline"))
        {
            settings.AirDropOn = settings.LocalSendOn = settings.MtaOn = settings.QuickShareOn = settings.HuaweiShareOn = settings.XiaomiShareOn = false;
        }
        else settings.Save();
        if (args.Contains("--offline")) settings.PluginsOn = [];
        L.Use(settings.Language);
        XiaomiLyraLog.Sink = Log;
        using var session = new SemaphoreSlim(1, 1);
        using var host = new ProtocolHost([
            new("mta2", s => s.MtaOn, MtaEngine.IsMtaPeer, MtaEngine.IsMtaRequest,
                () => ProcessProtocol.Detect("bluetooth/bluez-worker.py"), () => new MtaEngine()),
            new("localsend", s => s.LocalSendOn, LocalSendEngine.IsPeer, LocalSendEngine.IsRequest,
                () => Readiness.Yes, () => new LocalSendEngine(), SendsUrls: true, UntrustedNames: true),
            new("xiaomi", s => s.XiaomiShareOn, XiaomiShareEngine.IsPeer, XiaomiShareEngine.IsRequest,
                () => Readiness.Yes, () => new XiaomiShareEngine(), Resident: true),
            new("xiaomi-lyra", s => s.XiaomiShareOn, XiaomiLyraShareEngine.IsPeer, XiaomiLyraShareEngine.IsRequest,
                () => Readiness.Yes, () => new XiaomiLyraShareEngine()),
            Worker("quickshare", "bluetooth/quickshare-linux.py", s => s.QuickShareOn, "qs:", "qr:", true),
            Worker("huawei", "huaweishare/huaweishare-bridge.py", s => s.HuaweiShareOn, "hw:", "hr:"),
            Worker("airdrop", "airdrop/linux-engine.py", s => s.AirDropOn, "", "", true),
        ]);
        using var lifetime = new CancellationTokenSource();
        var plugins = new LinuxPlugins();
        var relay = new LinuxRelay(host, () => settings, session, Emit);
        var relayTask = relay.RunAsync(lifetime.Token);
        host.Log += Log;
        host.Event += (protocol, obj) =>
        {
            obj["protocol"] = protocol;
            bool autoAccept = LinuxReceivePolicy.Accept(settings, protocol, obj);
            if ((string?)obj["event"] == "asked") obj["auto_accept"] = autoAccept;
            Emit(obj);
            relay.Observe(protocol, obj);
            if (autoAccept &&
                (string?)obj["event"] == "asked" && (string?)obj["id"] is { } id)
                _ = Task.Run(async () => {
                    await session.WaitAsync();
                    try { host.Answer(id, true); }
                    finally { session.Release(); }
                });
        };
        Apply();
        using var networkPoll = new PeriodicTimer(TimeSpan.FromSeconds(10));
        var maintenance = Task.Run(async () =>
        {
            try
            {
                while (await networkPoll.WaitForNextTickAsync(lifetime.Token))
                {
                    await session.WaitAsync(lifetime.Token);
                    try { Apply(report: false); }
                    finally { session.Release(); }
                }
            }
            catch (OperationCanceledException) { }
        });
        Emit(new JsonObject { ["event"] = "ready", ["platform"] = "linux", ["upstream"] = "2.7.13" });
        ShowSettings();
        try
        {
            while (await Console.In.ReadLineAsync() is { } line)
            {
                if (line.Length > 1024 * 1024) { Log("Ignoring oversized command"); continue; }
                await session.WaitAsync();
                JsonObject? command = null;
                try
                {
                    command = JsonNode.Parse(line) as JsonObject;
                    if (command is null) continue;
                    var op = (string?)command["do"];
                    if (op == "quit") break;
                    switch (op)
                    {
                        case "look": host.Look((bool?)command["on"] ?? true); break;
                        case "answer": host.Answer((string)command["id"]!, (bool?)command["accept"] ?? false); break;
                        case "cancel":
                            var cancelId = (string)command["id"]!;
                            if ((string?)command["peer"] is { Length: > 0 } cancelPeer)
                                host.CancelSend(cancelPeer, cancelId);
                            else host.CancelRequest(cancelId);
                            break;
                        case "send":
                            var id = (string?)command["id"] ?? Guid.NewGuid().ToString("N");
                            var peer = (string)command["peer"]!;
                            var urls = command["urls"] is JsonArray;
                            var payload = ((command[urls ? "urls" : "files"] as JsonArray) ?? [])
                                .Select(x => (string)x!).ToArray();
                            if (payload.Length == 0) throw new ArgumentException("No files selected");
                            if (urls && !host.SendsUrls(peer)) throw new ArgumentException("This protocol does not support web links");
                            if (urls && payload.Any(u => !SendRules.IsSendableUrl(u))) throw new ArgumentException("Invalid web URL");
                            if (!urls && payload.Any(p => !File.Exists(p) || Directory.Exists(p))) throw new ArgumentException("Select regular files");
                            host.Send(id, peer, payload, urls);
                            break;
                        case "get": ShowSettings(); break;
                        case "plugins_reload": Apply(); ShowPlugins(); break;
                        case "plugin_reply":
                            var pluginId = (string)command["plugin"]!;
                            if (host.Get("plugin:" + pluginId) is ProcessProtocol pluginEngine)
                            {
                                command["do"] = "reply";
                                pluginEngine.PluginReply(command);
                            }
                            break;
                        case "set":
                            var merged = JsonSerializer.SerializeToNode(settings)!.AsObject();
                            foreach (var entry in (command["settings"] as JsonObject) ?? []) merged[entry.Key] = entry.Value?.DeepClone();
                            if (command["settings"] is JsonObject changed && changed.ContainsKey("Ask") && !changed.ContainsKey("AutoAcceptMode"))
                                merged["AutoAcceptMode"] = (bool?)changed["Ask"] == false ? "everyone" : "off";
                            var candidate = merged.Deserialize<Settings>() ?? throw new JsonException("Invalid settings");
                            candidate.Ask = candidate.AutoAcceptMode != "everyone";
                            candidate.Validate();
                            Directory.CreateDirectory(candidate.SaveFolder);
                            candidate.Save();
                            settings = candidate;
                            L.Use(settings.Language); Apply(); ShowSettings(); break;
                        case "xiaomi_pairing":
                            var engine = host.Get("xiaomi") as XiaomiShareEngine;
                            Emit(new JsonObject { ["event"] = "xiaomi_pairing", ["payload"] = engine?.PairingPayload(
                                (string?)command["ssid"] ?? "", (string?)command["key"] ?? "") });
                            break;
                        case "xiaomi_login":
                            _ = Task.Run(async () =>
                            {
                                try
                                {
                                    using var login = await XiaomiLyraAccountManager.BeginQrLoginAsync(lifetime.Token);
                                    Emit(new JsonObject { ["event"] = "xiaomi_login", ["image"] = login.ImagePath });
                                    await login.WaitAsync(lifetime.Token);
                                    Emit(new JsonObject { ["event"] = "xiaomi_login", ["state"] = "signed_in" });
                                }
                                catch (Exception e) { Emit(new JsonObject { ["event"] = "error", ["detail"] = e.Message }); }
                            });
                            break;
                        default: throw new ArgumentException("Unknown command: " + op);
                    }
                }
                catch (Exception e) when (e is JsonException or ArgumentException or InvalidOperationException or IOException)
                {
                    Emit(new JsonObject { ["event"] = "error", ["detail"] = e.Message });
                    if ((string?)command?["do"] == "send" && (string?)command["id"] is { } id)
                        Emit(new JsonObject { ["event"] = "send", ["id"] = id, ["state"] = "failed", ["reason"] = e.Message });
                }
                finally { session.Release(); }
            }
        }
        finally { lifetime.Cancel(); await Task.WhenAll(maintenance, relayTask); host.Dispose(); LinuxBluetooth.BluezTransport.Shutdown(); }
        return 0;

        void Apply(bool report = true)
        {
            plugins.Reload(host);
            var effective = JsonSerializer.Deserialize<Settings>(JsonSerializer.Serialize(settings))!;
            // The legacy LAN workers have no receive-only visibility command.
            // Pause those modules while hidden; retain the user's selected flags.
            if (!effective.Discoverable)
                effective.QuickShareOn = effective.HuaweiShareOn = effective.XiaomiShareOn = false;
            host.Apply(effective);
            if (!report) return;
            foreach (var name in new[] { "airdrop", "localsend", "mta2", "quickshare", "huawei", "xiaomi", "xiaomi-lyra" })
            {
                var ready = host.Detect().GetValueOrDefault(name, Readiness.No("Unknown protocol"));
                Emit(new JsonObject { ["event"] = "readiness", ["protocol"] = name, ["ready"] = ready.Ready, ["detail"] = ready.Reason });
            }
        }
        void ShowSettings() => Emit(new JsonObject { ["event"] = "settings", ["settings"] = JsonSerializer.SerializeToNode(settings) });
        void ShowPlugins() => Emit(new JsonObject { ["event"] = "plugins", ["entries"] = plugins.Entries.DeepClone() });
    }

    static ProtocolSpec Worker(string name, string script, Func<Settings, bool> enabled, string peerPrefix, string requestPrefix, bool urls = false) =>
        new(name, enabled,
            id => peerPrefix.Length == 0 ? !id.StartsWith("plugin:", StringComparison.Ordinal) : id.StartsWith(peerPrefix, StringComparison.Ordinal),
            id => requestPrefix.Length == 0 ? !id.StartsWith("pluginreq:", StringComparison.Ordinal) : id.StartsWith(requestPrefix, StringComparison.Ordinal),
            () => ProcessProtocol.Detect(script), () => new ProcessProtocol(name, script, enabled), SendsUrls: urls, UntrustedNames: name != "airdrop");
}
