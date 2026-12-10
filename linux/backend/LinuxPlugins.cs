// SPDX-License-Identifier: GPL-2.0-only
using System.Text.Json;
using System.Text.Json.Nodes;

namespace NekoDrop;

sealed class LinuxPlugins
{
    readonly HashSet<string> registered = [];
    public static string DataHome => Environment.GetEnvironmentVariable("XDG_DATA_HOME") is { Length: > 0 } path && Path.IsPathRooted(path)
        ? Path.Combine(path, "nekodrop") : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".local/share/nekodrop");
    public static string Root => Path.Combine(DataHome, "plugin-packages");
    public JsonArray Entries { get; private set; } = [];

    public void Reload(ProtocolHost host)
    {
        var entries = new JsonArray();
        if (Directory.Exists(Root))
            foreach (var folder in Directory.GetDirectories(Root).Order())
            {
                if (Path.GetFileName(folder).StartsWith('.')) continue;
                try
                {
                    if (new DirectoryInfo(folder).LinkTarget is not null) throw new FormatException("Plugin package is a symlink");
                    var path = Path.Combine(folder, PluginManifest.FileName);
                    if (new FileInfo(path).Length > 256 * 1024) throw new FormatException("Plugin manifest too large");
                    var manifest = PluginManifest.Parse(File.ReadAllText(path));
                    if (manifest.Id != Path.GetFileName(folder) || !manifest.FitsVersion(new Version(2, 7, 13)))
                        throw new FormatException("Plugin id or minimum version does not match");
                    if (manifest.Requires.Count > 0) throw new FormatException("Plugin dependencies are not supported yet");
                    var protocol = "plugin:" + manifest.Id;
                    var peer = protocol + ":";
                    var request = "pluginreq:" + manifest.Id + ":";
                    entries.Add(JsonSerializer.SerializeToNode(manifest, PluginCommands.Json));
                    if (registered.Add(manifest.Id))
                        host.Add(new(protocol, s => s.Discoverable && s.PluginsOn.Contains(manifest.Id) && File.Exists(path),
                            id => id.StartsWith(peer, StringComparison.Ordinal),
                            id => id.StartsWith(request, StringComparison.Ordinal),
                            () => ProcessProtocol.Detect("plugins/worker.py"),
                            () => new ProcessProtocol(protocol, "plugins/worker.py",
                                s => s.Discoverable && s.PluginsOn.Contains(manifest.Id) && File.Exists(path), folder),
                            UntrustedNames: true));
                }
                catch (Exception error) when (error is IOException or FormatException or UnauthorizedAccessException or JsonException)
                {
                    entries.Add(new JsonObject { ["Id"] = Path.GetFileName(folder), ["Error"] = error.Message });
                }
            }
        Entries = entries;
    }

    public static string Revision(string folder)
    {
        var id = Path.GetFileName(folder);
        return string.Join(":", new[] { Path.Combine(folder, PluginManifest.FileName),
            Path.Combine(DataHome, "module-settings", id + ".json"), Path.Combine(DataHome, "module-settings", id + ".secrets") }
            .Select(f => File.GetLastWriteTimeUtc(f).Ticks));
    }
}
