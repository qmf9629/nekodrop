// SPDX-License-Identifier: GPL-2.0-only
namespace NekoDrop;

internal static class AppDataPaths
{
    // GetFolderPath may return an empty string when an XDG directory has not
    // been created yet. Never let that turn identity paths into relative paths.
    internal static string LocalData
    {
        get
        {
            if (!OperatingSystem.IsLinux())
                return Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            var configured = Environment.GetEnvironmentVariable("XDG_DATA_HOME");
            return !string.IsNullOrEmpty(configured) && System.IO.Path.IsPathRooted(configured)
                ? configured : System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".local", "share");
        }
    }
}
