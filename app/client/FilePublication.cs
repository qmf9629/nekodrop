// SPDX-License-Identifier: GPL-2.0-only
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;

namespace NekoDrop;

/// <summary>Publish a complete staged file without replacing a concurrent receive.</summary>
internal static class FilePublication
{
    [DllImport("libc", EntryPoint = "renameat2", SetLastError = true)]
    static extern int RenameNoReplace(int oldDir, [MarshalAs(UnmanagedType.LPUTF8Str)] string source,
        int newDir, [MarshalAs(UnmanagedType.LPUTF8Str)] string destination, uint flags);
    [DllImport("libc", EntryPoint = "link", SetLastError = true)]
    static extern int Link([MarshalAs(UnmanagedType.LPUTF8Str)] string source,
        [MarshalAs(UnmanagedType.LPUTF8Str)] string destination);

    public static void MoveNew(string source, string destination)
    {
        if (!OperatingSystem.IsLinux()) { File.Move(source, destination, overwrite: false); return; }
        int error;
        try
        {
            if (RenameNoReplace(-100, source, -100, destination, 1) == 0) return; // AT_FDCWD, RENAME_NOREPLACE
            error = Marshal.GetLastPInvokeError();
            if (error is not (22 or 38 or 95)) // old kernel/filesystem: EINVAL, ENOSYS, EOPNOTSUPP
                throw new IOException(new Win32Exception(error).Message, error);
        }
        catch (EntryPointNotFoundException) { }
        // link() is also exclusive. Both files live in the receive directory.
        if (Link(source, destination) != 0)
        {
            error = Marshal.GetLastPInvokeError();
            throw new IOException(new Win32Exception(error).Message, error);
        }
        File.Delete(source);
    }
}
