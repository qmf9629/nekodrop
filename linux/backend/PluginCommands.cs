// SPDX-License-Identifier: GPL-2.0-only
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace NekoDrop;

static class PluginCommands
{
    public static readonly JsonSerializerOptions Json = new() { IncludeFields = true };
    public static async Task<int> Run(string command)
    {
        try
        {
            var text = await Console.In.ReadToEndAsync();
            if (text.Length > 4 * 1024 * 1024) throw new ArgumentException("Plugin command too large");
            object result;
            if (command == "--plugin-manifest")
            {
                var manifest = PluginManifest.Parse(text);
                if (!manifest.FitsVersion(new Version(2, 7, 13))) throw new FormatException("Plugin needs a newer nekodrop");
                if (manifest.Requires.Count > 0) throw new FormatException("Plugin dependencies are not supported yet");
                if (manifest.Settings.Any(s => s.Type == "folder" && (string?)s.Default is { Length: > 0 }))
                    throw new FormatException("Folder access must be selected by the user; use an empty default");
                result = manifest;
            }
            else if (command == "--store-list")
            {
                var sources = JsonSerializer.Deserialize<string[]>(text) ?? [];
                if (sources.Length > 20) throw new ArgumentException("Too many store sources");
                var themes = new List<ThemeEntry>();
                var (entries, problems) = await StoreCatalog.Load(sources, themes);
                result = new { Entries = entries, Themes = themes, Problems = problems };
            }
            else if (command == "--store-verify")
            {
                var request = JsonNode.Parse(text)!.AsObject();
                var bytes = Convert.FromBase64String((string)request["data"]!);
                if (!StoreCatalog.Verify(bytes, (string)request["signature"]!))
                    throw new FormatException("Catalog signature rejected");
                var problems = new List<string>();
                result = new { Entries = StoreCatalog.ParseIndex(System.Text.Encoding.UTF8.GetString(bytes), StoreCatalog.Official, true, problems),
                    Themes = StoreCatalog.ParseThemes(System.Text.Encoding.UTF8.GetString(bytes), StoreCatalog.Official, true, problems), Problems = problems };
            }
            else throw new ArgumentException("Unknown plugin command");
            Console.WriteLine(JsonSerializer.Serialize(result, Json));
            return 0;
        }
        catch (Exception error) when (error is FormatException or ArgumentException or JsonException or IOException or InvalidOperationException)
        {
            Console.Error.WriteLine(error.Message);
            return 1;
        }
    }
}

// Portable catalog limits; Windows installer/updater classes are not linked.
static class PluginInstaller
{
    public const long MaxPackageBytes = 512L * 1024 * 1024;
    public static string Sha256(string file) => Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(file))).ToLowerInvariant();
}
static class Theme
{
    public const long MaxZipPackBytes = 16L * 1024 * 1024;
    public const string FileExtension = ".nekotheme";
}
static class Updater
{
    public static readonly string[] Mirrors = [];
}
