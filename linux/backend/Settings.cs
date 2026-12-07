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
    public bool QuickShareHotspot { get; set; }
    public bool HuaweiShareOn { get; set; }
    public bool MtaOn { get; set; }
    public bool AirDropOn { get; set; } = true;
    public bool Ask { get; set; } = true;
    public string AutoAcceptMode { get; set; } = "off";
    public List<string> AlwaysAccept { get; set; } = [];
    public string Language { get; set; } = "auto";
    public string Theme { get; set; } = "";
    public bool Hotkey { get; set; }
    public string HotkeyKeys { get; set; } = "Ctrl+Alt+N";
    public bool DragFloatWindow { get; set; }
    public string DeviceView { get; set; } = "list";
    public bool FinderLook { get; set; }
    public string HubIcon { get; set; } = "auto";
    public bool ShowTransferSpeed { get; set; } = true;
    public bool AutoConvertHeic { get; set; } = true;
    public bool AutoCopyReceivedText { get; set; }
    public List<string> DefaultDevices { get; set; } = [];
    public List<string> PluginsOn { get; set; } = [];
    public List<string> StoreSources { get; set; } = [];
    public bool RelayOn { get; set; }
    public List<RelayRuleData> RelayRules { get; set; } = [];
    public string ServiceId { get; set; } = Convert.ToHexString(System.Security.Cryptography.RandomNumberGenerator.GetBytes(6)).ToLowerInvariant();
    public string AwdlInterface { get; set; } = "awdl0";
    public string MediaFormat { get; set; } = "compatible";
    public string AppleIdentity { get; set; } = "";
    public bool AppleRefresh { get; set; } = true;
    public string Receive { get; set; } = "everyone";

    static string ConfigHome => Environment.GetEnvironmentVariable("XDG_CONFIG_HOME") is { Length: > 0 } home && Path.IsPathRooted(home)
        ? home : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".config");
    public static string FilePath => Path.Combine(ConfigHome, "nekodrop", "settings.json");
    public static Settings Load()
    {
        var loaded = File.Exists(FilePath) ? JsonSerializer.Deserialize<Settings>(File.ReadAllText(FilePath)) ?? new() : new();
        if (!loaded.Ask && loaded.AutoAcceptMode == "off") loaded.AutoAcceptMode = "everyone";
        loaded.Ask = loaded.AutoAcceptMode != "everyone";
        return loaded;
    }

    public void Validate()
    {
        if (string.IsNullOrWhiteSpace(DeviceName) || DeviceName.Length > 128 || DeviceName.Any(char.IsControl) ||
            string.IsNullOrWhiteSpace(SaveFolder) || !Path.IsPathRooted(SaveFolder))
            throw new ArgumentException("Use a device name and an absolute receive folder");
        if (Language is null || Theme is null || AppleIdentity is null ||
            !System.Text.RegularExpressions.Regex.IsMatch(AwdlInterface ?? "", @"\A[A-Za-z0-9_.-]{1,15}\z") ||
            Receive is not ("everyone" or "contacts") || MediaFormat is not ("compatible" or "original"))
            throw new ArgumentException("Invalid Linux protocol settings");
        if (HotkeyKeys is null || HotkeyKeys.Length > 80 || HotkeyKeys.Any(char.IsControl) ||
            DefaultDevices is null || DefaultDevices.Count > 100 ||
            DefaultDevices.Any(t => t is null || t.Length > 1024 || t.Split('\n') is not [ { Length: > 0 }, { Length: > 0 }, { Length: > 0 } ]))
            throw new ArgumentException("Invalid desktop integration settings");
        LinuxRelay.Validate(this);
        if (AutoAcceptMode is not ("off" or "contacts" or "everyone") || AlwaysAccept is null ||
            AlwaysAccept.Count > 100 || AlwaysAccept.Any(value => value is null || value.Length > 512 ||
                value.Any(char.IsControl) || !value.Contains('|')))
            throw new ArgumentException("Invalid receive confirmation settings");
        if (DeviceView is not ("list" or "radar" or "grid") || HubIcon is not ("auto" or "desktop" or "laptop"))
            throw new ArgumentException("Invalid device presentation settings");
        if (PluginsOn is null || PluginsOn.Count > 100 || PluginsOn.Any(id => id is null ||
                !System.Text.RegularExpressions.Regex.IsMatch(id, @"\A[a-z0-9][a-z0-9.-]{2,63}\z")))
            throw new ArgumentException("Invalid enabled plugins");
        if (StoreSources is null || StoreSources.Count > 20 || StoreSources.Any(source => source is null || StoreCatalog.NormalizeRepo(source) is null))
            throw new ArgumentException("Invalid store sources");
    }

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
