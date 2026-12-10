// SPDX-License-Identifier: GPL-2.0-only
using System.Text;

namespace NekoDrop;

// Only explicit transport stages are persisted, without protocol bodies or file names.
static class MtaDiagnostics
{
    static readonly object gate = new();
    public static void Write(string message)
    {
        try
        {
            lock (gate)
            {
                var state = Environment.GetEnvironmentVariable("XDG_STATE_HOME");
                if (string.IsNullOrEmpty(state) || !Path.IsPathRooted(state))
                    state = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".local", "state");
                var folder = Path.Combine(state, "nekodrop");
                Directory.CreateDirectory(folder, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
                var path = Path.Combine(folder, "mta.log");
                if (File.Exists(path) && new FileInfo(path).Length > 1024 * 1024)
                    File.Move(path, path + ".1", overwrite: true);
                using var stream = new FileStream(path, new FileStreamOptions { Mode = FileMode.Append, Access = FileAccess.Write,
                    Share = FileShare.ReadWrite, UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite });
                using var writer = new StreamWriter(stream, new UTF8Encoding(false));
                writer.WriteLine($"{DateTimeOffset.Now:yyyy-MM-dd HH:mm:ss zzz} {message.Replace("\r", "\\r").Replace("\n", "\\n")}");
            }
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
    }
}
