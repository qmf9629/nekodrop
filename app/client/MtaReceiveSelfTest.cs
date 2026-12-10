// SPDX-License-Identifier: GPL-2.0-only
using System.IO;
using System.IO.Compression;

namespace NekoDrop;

internal static class MtaReceiveSelfTest
{
    internal static async Task<int> RunAsync()
    {
        var dir = Directory.CreateTempSubdirectory("nekodrop-mta-test-");
        try
        {
            const string name = "photo.jpg";
            byte[] payload = [1, 2, 3, 4];
            using var archive = new MemoryStream();
            using (var zip = new ZipArchive(archive, ZipArchiveMode.Create, leaveOpen: true))
            using (var entry = zip.CreateEntry(name, CompressionLevel.NoCompression).Open())
                entry.Write(payload);
            var bytes = archive.ToArray();
            var bodyOffset = 30 + BitConverter.ToUInt16(bytes, 26) + BitConverter.ToUInt16(bytes, 28);

            using var truncated = new MemoryStream(bytes, 0, bodyOffset + 2);
            try
            {
                await MtaEngine.TryStreamUnpackStoredZipAsync(truncated, dir.FullName, _ => { }, default);
                throw new InvalidOperationException("Truncated entry reported success");
            }
            catch (EndOfStreamException) { }
            if (dir.GetFileSystemInfos().Length != 0)
                throw new InvalidOperationException("Interrupted receive left a file in the destination");

            // The compressed ZIP path copies an entry stream into the same staging writer.
            using var cancelled = new CancellationTokenSource();
            try
            {
                await MtaEngine.SaveZipEntryAsync(dir.FullName, name, payload.Length, async output =>
                {
                    await output.WriteAsync(payload);
                    cancelled.Cancel();
                }, cancelled.Token);
                throw new InvalidOperationException("Cancelled entry reported success");
            }
            catch (OperationCanceledException) { }
            if (dir.GetFileSystemInfos().Length != 0)
                throw new InvalidOperationException("Cancelled receive left a file in the destination");

            var existing = Path.Combine(dir.FullName, name);
            await File.WriteAllTextAsync(existing, "existing");
            archive.Position = 0;
            var (saved, _) = await MtaEngine.TryStreamUnpackStoredZipAsync(archive, dir.FullName, _ => { }, default);
            if (saved is not ["photo (1).jpg"] || !File.ReadAllBytes(Path.Combine(dir.FullName, saved[0])).SequenceEqual(payload)
                || await File.ReadAllTextAsync(existing) != "existing" || dir.GetFileSystemInfos().Length != 2)
                throw new InvalidOperationException("Retry did not preserve the existing file and publish the received bytes");

            const string sharedName = "clip.mp4";
            Directory.CreateDirectory(Path.Combine(dir.FullName, sharedName));
            var publish = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var transfers = Enumerable.Range(0, 8).Select(i => MtaEngine.SaveZipEntryAsync(dir.FullName, sharedName, 1, async output =>
            {
                output.WriteByte((byte)i);
                await publish.Task;
            }, default)).ToArray();
            publish.SetResult();
            var names = await Task.WhenAll(transfers);
            for (int i = 0; i < names.Length; i++)
            {
                if (!names.Contains($"clip ({i + 1}).mp4") || File.ReadAllBytes(Path.Combine(dir.FullName, names[i])) is not [var value] || value != i)
                    throw new InvalidOperationException("Simultaneous receives lost a file or overwrote another transfer");
            }
            if (!Directory.Exists(Path.Combine(dir.FullName, sharedName)) || dir.GetFiles("*.part").Length != 0)
                throw new InvalidOperationException("Same-name directory was replaced or staging was left behind");

            // Security checks: MTA thumbnail SSRF prevention and Mark-of-the-Web (Zone.Identifier).
            if (MtaEngine.TryBuildThumbnailUri("192.168.1.5", 38771, "/thumb?id=1")?.AbsoluteUri != "https://192.168.1.5:38771/thumb?id=1")
                throw new InvalidOperationException("Valid MTA thumbnail path was rejected");
            foreach (var badThumb in new[] { "@evil.com/x", "//evil.com/x", "https://evil.com/x", "/\\evil.com/x", "/ok\r\nHost: evil.com", "" })
                if (MtaEngine.TryBuildThumbnailUri("192.168.1.5", 38771, badThumb) is not null)
                    throw new InvalidOperationException($"Unsafe MTA thumbnail path was accepted: {badThumb}");
            var motwFile = Path.Combine(dir.FullName, "motw-test.txt");
            await File.WriteAllTextAsync(motwFile, "hello");
            DownloadMarker.MarkPath(motwFile, dir.FullName);
            if (OperatingSystem.IsWindows())
            {
                var zoneText = await File.ReadAllTextAsync(motwFile + ":Zone.Identifier");
                if (!zoneText.Contains("ZoneId=3", StringComparison.Ordinal))
                    throw new InvalidOperationException($"Zone.Identifier missing ZoneId=3: {zoneText}");
            }
            else if (File.Exists(motwFile + ":Zone.Identifier"))
                throw new InvalidOperationException("An NTFS download marker became a separate POSIX file");
            return 0;
        }
        catch (Exception e)
        {
            Console.Error.WriteLine(e);
            return 1;
        }
        finally { dir.Delete(recursive: true); }
    }
}
