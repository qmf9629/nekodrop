// SPDX-License-Identifier: GPL-2.0-only
using System.Text.Json.Nodes;
using System.Threading.Channels;

namespace NekoDrop;

/// <summary>
/// Forward completed, accepted receives using upstream rules. All host access
/// runs under the command semaphore; engine callbacks only enqueue snapshots.
/// Received originals are always kept, including on unavailable destinations.
/// </summary>
sealed class LinuxRelay(ProtocolHost host, Func<Settings> settings, SemaphoreSlim session,
    Action<JsonObject> emit)
{
    sealed record Peer(string Protocol, string Id, string Name);
    sealed record Incoming(RelayEnd Target, string Folder, string Sender, string Protocol, string? Peer);
    readonly Channel<(string Protocol, JsonObject Event)> events = Channel.CreateUnbounded<(string, JsonObject)>(
        new UnboundedChannelOptions { SingleReader = true, AllowSynchronousContinuations = false });
    readonly Dictionary<string, Peer> peers = new(StringComparer.Ordinal);
    readonly Dictionary<string, Incoming> incoming = new(StringComparer.Ordinal);
    readonly Dictionary<string, string> outgoing = new(StringComparer.Ordinal);

    public static void Validate(Settings candidate)
    {
        if (candidate.RelayRules is null || candidate.RelayRules.Count > 100)
            throw new ArgumentException("Use at most 100 relay rules");
        var rules = new List<RelayRule>();
        foreach (var data in candidate.RelayRules)
        {
            if (data is null || RelayRule.FromData(data) is not { } rule || rule.From.Same(rule.To))
                throw new ArgumentException("Choose distinct AirDrop, MTA or LocalSend relay endpoints");
            foreach (var end in new[] { rule.From, rule.To })
                if (end.Protocol == RelayEnd.LocalSend && !LocalSendEngine.IsPeer(end.Key))
                    throw new ArgumentException("Use the LocalSend peer ID, not its display name");
            if (rules.Any(r => r.From.Same(rule.From)))
                throw new ArgumentException("A relay source can have only one destination");
            rules.Add(rule);
        }
    }

    public void Observe(string protocol, JsonObject obj)
    {
        var kind = (string?)obj["event"];
        if (kind is "peer" or "peer_gone" or "asked" or "answered" or "stored" or "lost" ||
            kind == "send" && (string?)obj["state"] is "sent" or "failed" or "declined" or "cancelled")
            events.Writer.TryWrite((protocol, (JsonObject)obj.DeepClone()));
    }

    public async Task RunAsync(CancellationToken cancellation)
    {
        try
        {
            await foreach (var (protocol, obj) in events.Reader.ReadAllAsync(cancellation))
            {
                await session.WaitAsync(cancellation);
                try { Handle(protocol, obj); }
                catch (Exception e) when (e is IOException or ArgumentException or InvalidOperationException or UnauthorizedAccessException)
                {
                    Report((string?)obj["id"] ?? "", "failed", e.Message);
                }
                finally { session.Release(); }
            }
        }
        catch (OperationCanceledException) when (cancellation.IsCancellationRequested) { }
    }

    void Handle(string protocol, JsonObject obj)
    {
        if ((string?)obj["id"] is not { } id) return;
        var current = settings();
        switch ((string?)obj["event"])
        {
            case "peer": peers[id] = new(protocol, id, (string?)obj["name"] ?? id); break;
            case "peer_gone": peers.Remove(id); break;
            case "asked":
                // Rules do not bypass the ordinary receive confirmation. LAN
                // sender aliases never identify a source; LocalSend uses its ID.
                if (current.RelayOn && Relay.TargetFor(Relay.Working(Relay.Load(current.RelayRules), current),
                    protocol, (string?)obj["peer"], (string?)obj["sender"] ?? "") is { } target)
                    incoming[id] = new(target, Path.GetFullPath(current.SaveFolder), (string?)obj["sender"] ?? "",
                        protocol, (string?)obj["peer"]);
                break;
            case "lost": incoming.Remove(id); break;
            case "answered" when (string?)obj["how"] != "accepted": incoming.Remove(id); break;
            case "stored":
                if (!incoming.Remove(id, out var received)) break;
                var activeTarget = current.RelayOn ? Relay.TargetFor(Relay.Working(Relay.Load(current.RelayRules), current),
                    received.Protocol, received.Peer, received.Sender) : null;
                if (activeTarget is null || !activeTarget.Same(received.Target))
                {
                    Report(id, "kept", "Relay rule was changed or disabled; received files remain local");
                    break;
                }
                var targets = peers.Values.Where(p => p.Protocol == received.Target.Protocol &&
                    received.Target.Same(new RelayEnd(p.Protocol,
                        p.Protocol == RelayEnd.LocalSend ? p.Id : p.Name, p.Name))).ToArray();
                if (targets.Length != 1 || host.Get(received.Target.Protocol) is null)
                {
                    Report(id, "kept", targets.Length > 1 ? "Destination name is ambiguous; files remain local"
                        : "Destination is unavailable; files remain local");
                    break;
                }
                var folder = Path.GetFullPath((string?)obj["folder"] ?? received.Folder);
                if (folder != received.Folder) throw new IOException("Receive folder changed; files remain local");
                var files = new List<string>();
                foreach (var node in (obj["names"] as JsonArray) ?? [])
                {
                    var name = (string?)node;
                    if (string.IsNullOrEmpty(name) || name != Path.GetFileName(name) || name is "." or "..")
                        throw new IOException("Invalid received filename; files remain local");
                    // Links are local metadata, not files to pass on by rule.
                    if (Path.GetExtension(name).ToLowerInvariant() is ".url" or ".webloc") continue;
                    var path = Path.Combine(folder, name);
                    if (!File.Exists(path) || new FileInfo(path).LinkTarget is not null)
                        throw new IOException("Received file is unavailable; files remain local");
                    if (!files.Contains(path, StringComparer.Ordinal)) files.Add(path);
                }
                if (files.Count == 0)
                {
                    Report(id, "kept", "No regular received files to forward");
                    break;
                }
                var sendId = "relay-" + Guid.NewGuid().ToString("N");
                outgoing[sendId] = id;
                Report(sendId, "sending", received.Sender + " → " + received.Target.Label, id, targets[0].Id);
                host.Send(sendId, targets[0].Id, files, urls: false);
                break;
            case "send":
                if (outgoing.Remove(id, out var source))
                    Report(id, (string?)obj["state"] ?? "failed", (string?)obj["reason"] ?? "Received originals kept locally", source);
                break;
        }
    }

    void Report(string id, string state, string detail, string? source = null, string? peer = null) => emit(new JsonObject {
        ["event"] = "relay", ["id"] = id, ["source"] = source, ["peer"] = peer, ["state"] = state, ["detail"] = detail });
}
