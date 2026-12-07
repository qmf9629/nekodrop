// SPDX-License-Identifier: GPL-2.0-only
using System.Text.Json;
using System.Runtime.Versioning;

[assembly: SupportedOSPlatform("linux")]

namespace NekoDrop;

// The portable engines use the same setting names as the Windows client.
public sealed class Settings
{
    public string DeviceName { get; set; } = Environment.MachineName;
    public string SaveFolder { get; set; } = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads", "nekodrop");
    public bool Discoverable { get; set; } = true;
    public bool LocalSendOn { get; set; }
    public bool XiaomiShareOn { get; set; }
    public bool QuickShareOn { get; set; }
    public bool HuaweiShareOn { get; set; }
    public bool MtaOn { get; set; }
    public bool AirDropOn { get; set; } = true;
    public bool Ask { get; set; } = true;
    public string Language { get; set; } = "auto";
    public string Theme { get; set; } = "";
    public bool RelayOn { get; set; }
    public List<RelayRuleData> RelayRules { get; set; } = [];
    public string ServiceId { get; set; } = Convert.ToHexString(System.Security.Cryptography.RandomNumberGenerator.GetBytes(6)).ToLowerInvariant();
    public string AwdlInterface { get; set; } = "awdl0";
    public string MediaFormat { get; set; } = "compatible";
    public string AppleIdentity { get; set; } = "";
    public string Receive { get; set; } = "everyone";

    static string ConfigHome => Environment.GetEnvironmentVariable("XDG_CONFIG_HOME") is { Length: > 0 } home && Path.IsPathRooted(home)
        ? home : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".config");
    public static string FilePath => Path.Combine(ConfigHome, "nekodrop", "settings.json");
    public static Settings Load() => File.Exists(FilePath)
        ? JsonSerializer.Deserialize<Settings>(File.ReadAllText(FilePath)) ?? new() : new();

    public void Save()
    {
        var folder = Path.GetDirectoryName(FilePath)!;
        Directory.CreateDirectory(folder, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        var temp = FilePath + ".tmp";
        using (var file = new FileStream(temp, new FileStreamOptions {
            Mode = FileMode.Create, Access = FileAccess.Write,
            UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite }))
            JsonSerializer.Serialize(file, this, new JsonSerializerOptions { WriteIndented = true });
        File.Move(temp, FilePath, overwrite: true);
    }
}

public interface IBridgeEngine : IShareProtocol
{
    void SendFiles(string id, string peer, IEnumerable<string> files);
    void IShareProtocol.SendFiles(string id, string peer, IReadOnlyList<string> files) => SendFiles(id, peer, (IEnumerable<string>)files);
}

static class SendRules
{
    public static bool IsSendableUrl(string? value) => !string.IsNullOrWhiteSpace(value)
        && !value.Any(ch => char.IsWhiteSpace(ch) || char.IsControl(ch))
        && Uri.TryCreate(value, UriKind.Absolute, out var uri)
        && uri.Scheme is "http" or "https" && uri.Host.Length > 0;
}

static class MediaHelper
{
    static readonly HashSet<string> images = new(StringComparer.OrdinalIgnoreCase) {
        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".heif", ".webp" };
    public static bool IsImage(string path) => images.Contains(Path.GetExtension(path));
    public static bool IsMotion(string path) => Path.GetExtension(path).ToLowerInvariant() is ".mov" or ".mp4";
    public static bool IsInsideFolder(string file, string folder) => Path.GetFullPath(file).StartsWith(
        Path.GetFullPath(folder).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar, StringComparison.Ordinal);
}
