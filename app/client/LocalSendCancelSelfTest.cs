// SPDX-License-Identifier: GPL-2.0-only
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Text.Json.Nodes;

namespace NekoDrop;

internal static class LocalSendCancelSelfTest
{
    const string Api = "/api/localsend/v2/";
    const string Fingerprint = "fixture";
    const string Link = "https://example.invalid/link";
    const string Session = "session+id&1";
    const string Token = "file-token";
    const BindingFlags PrivateInstance = BindingFlags.Instance | BindingFlags.NonPublic;

    enum Scenario { LinkCancelAfterFallback, LinkDirect, LinkCancelBeforeSession, CancelError, CancelTimeout, LinkDeclined, LinkUploaded, FileCancel }

    public static async Task<int> RunAsync()
    {
        var path = Path.GetTempFileName();
        try
        {
            Require(IncomingFileName.Sanitize(@"folder\nested/photo.jpg. ") == "photo.jpg", "Windows leaf or suffix was lost");
            Require(IncomingFileName.Sanitize("aux.txt") == "_aux.txt", "Windows device name was not replaced");
            Require(IncomingFileName.Sanitize("LPT².txt") == "_LPT².txt", "Windows superscript device name was not replaced");
            Require(IncomingFileName.Sanitize(" . ", "xiaomi-file") == "xiaomi-file", "Empty name lost the caller's fallback");
            var longName = IncomingFileName.Sanitize(new string('a', 194) + "\U0001F431" + new string('b', 30) + ".txt");
            Require(longName == new string('a', 194) + ".txt", "Length limit split a Unicode character or lost the extension");
            Require(IncomingFileName.Sanitize("name." + new string('a', 300)).Length <= 200, "Long extension bypassed the length limit");

            var first = new LocalSendEngine.RxFile { Id = "first", Name = "one.txt", Size = 1 };
            var second = new LocalSendEngine.RxFile { Id = "second", Name = "two.txt", Size = 1 };
            Require(first.TryBeginUpload() && second.TryBeginUpload(), "Different files must be allowed to upload independently");
            Require(!first.TryBeginUpload(), "An active file must have only one writer");
            first.EndUpload();
            Require(first.TryBeginUpload(), "An unfinished file must be eligible again after cleanup");

            var scoped = new Uri("https://[fe80::1%5]:53317/api/localsend/v2/prepare-upload");
            Require(LocalSendEngine.GetReceiverBaseUrl(scoped) == "https://[fe80::1%5]:53317",
                "prepare-upload endpoint lost its IPv6 scope ID");
            Console.WriteLine("PASS LocalSend scoped IPv6 endpoint");
            await CheckSaveFolderRecoveryAsync();
            Console.WriteLine("PASS LocalSend save folder recovery and same-name directory");

            await File.WriteAllTextAsync(path, "fixture file");
            foreach (var scenario in Enum.GetValues<Scenario>())
            {
                await CheckAsync(scenario, path);
                Console.WriteLine($"PASS LocalSend {scenario}");
            }
            return 0;
        }
        catch (Exception e)
        {
            Console.Error.WriteLine(e);
            return 1;
        }
        finally { File.Delete(path); }
    }

    static async Task CheckSaveFolderRecoveryAsync()
    {
        var dir = Directory.CreateTempSubdirectory("nekodrop-ls-save-");
        try
        {
            var blocked = Path.Combine(dir.FullName, "existing.txt");
            File.WriteAllText(blocked, "keep");
            Directory.CreateDirectory(Path.Combine(dir.FullName, "report.txt"));
            Directory.CreateDirectory(Path.Combine(dir.FullName, "report (1).txt"));
            using var engine = new LocalSendEngine();
            var failures = 0;
            engine.Event += e =>
            {
                if ((string?)e["event"] == "asked") engine.Answer((string)e["id"]!, true);
                if ((string?)e["event"] == "lost") failures++;
            };
            var reqType = typeof(LocalSendEngine).GetNestedType("HttpReq", BindingFlags.NonPublic)!;
            var prepare = typeof(LocalSendEngine).GetMethod("PrepareUploadAsync", PrivateInstance)!;
            async Task<int> ReceiveEmptyFile(string folder)
            {
                engine.Apply(new Settings { SaveFolder = folder, Discoverable = true, LocalSendOn = false });
                using var body = new MemoryStream(Encoding.UTF8.GetBytes(
                    """{"files":{"fixture":{"fileName":"report.txt","size":0}}}"""));
                var req = Activator.CreateInstance(reqType)!;
                reqType.GetField("Body")!.SetValue(req, body);
                var upload = (Task<(int Status, JsonNode? Data)>)prepare.Invoke(
                    engine, [req, IPAddress.Loopback, CancellationToken.None])!;
                return (await upload).Status;
            }

            Require(await ReceiveEmptyFile(Path.Combine(blocked, "downloads")) == 500 && failures == 1,
                "An unavailable folder must fail the receive once");
            var saved = Path.Combine(dir.FullName, "report (2).txt");
            Require(await ReceiveEmptyFile(dir.FullName) == 204 && File.Exists(saved) && new FileInfo(saved).Length == 0,
                "Retry must succeed immediately and skip both same-name directories");
            Require(File.ReadAllText(blocked) == "keep", "The existing file was changed");
        }
        finally { dir.Delete(recursive: true); }
    }

    static async Task CheckAsync(Scenario scenario, string path)
    {
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        var ct = timeout.Token;
        using var server = new TcpListener(IPAddress.Loopback, 0);
        server.Start();
        using var engine = new LocalSendEngine();
        using var http = new HttpClient(new SocketsHttpHandler { UseProxy = false }) { Timeout = Timeout.InfiniteTimeSpan };
        // Seed discovery and the HTTP client without starting multicast or the app's LAN listener.
        typeof(LocalSendEngine).GetField("_http", PrivateInstance)!.SetValue(engine, http);
        var port = ((IPEndPoint)server.LocalEndpoint).Port;
        Remember(engine, port, scenario == Scenario.LinkCancelAfterFallback ? "https" : "http");

        var terminal = new TaskCompletionSource<JsonObject>(TaskCreationOptions.RunContinuationsAsynchronously);
        long terminalAt = 0;
        const string id = "fixture-send";
        engine.Event += e =>
        {
            if ((string?)e["id"] == id && (string?)e["state"] is "failed" or "sent" or "declined")
            {
                terminalAt = Stopwatch.GetTimestamp();
                terminal.TrySetResult(e);
            }
        };

        if (scenario == Scenario.FileCancel)
            engine.SendFiles(id, LocalSendEngine.PeerPrefix + Fingerprint, [path]);
        else
            engine.SendUrls(id, LocalSendEngine.PeerPrefix + Fingerprint, [Link]);

        if (scenario == Scenario.LinkCancelAfterFallback)
        {
            // The fixture only speaks HTTP despite the announcement.
            using var tls = await server.AcceptTcpClientAsync(ct);
            var firstByte = new byte[1];
            await tls.GetStream().ReadExactlyAsync(firstByte, ct);
            Require(firstByte[0] == 0x16, "prepare-upload did not start with the advertised TLS protocol");
        }

        var prepare = await ReadAsync(server, ct);
        using var prepareConnection = prepare.Connection;
        Require(prepare.Target == Api + "prepare-upload", $"unexpected first request {prepare.Target}");
        var file = ((JsonObject)JsonNode.Parse(prepare.Body)!["files"]!).Single();
        if (scenario != Scenario.FileCancel)
            Require((string?)file.Value?["preview"] == Link, "prepare-upload did not contain the URL preview");

        var expectedState = "failed";
        switch (scenario)
        {
            case Scenario.LinkDirect:
                await ReplyAsync(prepareConnection, 204, ct);
                expectedState = "sent";
                break;
            case Scenario.LinkDeclined:
                await ReplyAsync(prepareConnection, 403, ct);
                expectedState = "declined";
                break;
            case Scenario.LinkCancelBeforeSession:
                engine.Cancel(id);
                break;
            default:
            {
                var answer = new JsonObject { ["sessionId"] = Session, ["files"] = new JsonObject { [file.Key] = Token } };
                await ReplyAsync(prepareConnection, 200, ct, answer.ToJsonString());
                var upload = await ReadAsync(server, ct);
                using var uploadConnection = upload.Connection;
                var sessionQuery = $"?sessionId={Uri.EscapeDataString(Session)}";
                Require(upload.Target == $"{Api}upload{sessionQuery}&fileId={file.Key}&token={Token}", "wrong upload session, file ID, or token");
                Require(upload.Body == (scenario == Scenario.FileCancel ? "fixture file" : Link), "wrong upload body");

                if (scenario == Scenario.LinkUploaded)
                {
                    await ReplyAsync(uploadConnection, 200, ct);
                    expectedState = "sent";
                    break;
                }

                using var newEndpoint = new TcpListener(IPAddress.Loopback, 0);
                if (scenario == Scenario.LinkCancelAfterFallback)
                {
                    newEndpoint.Start();
                    Remember(engine, ((IPEndPoint)newEndpoint.LocalEndpoint).Port, "https");
                }
                var cancelAt = Stopwatch.GetTimestamp();
                engine.Cancel(id);
                // A busy runner may resume the listener after the independent
                // cancel timeout has fired. Check the actual request, and measure
                // the terminal event in its callback instead of racing observers.
                var cancel = await ReadAsync(server, ct);
                using var cancelConnection = cancel.Connection;
                Require(cancel.Target == Api + "cancel" + sessionQuery, "cancel did not carry the upload session ID");
                if (scenario == Scenario.CancelTimeout)
                {
                    await terminal.Task.WaitAsync(ct);
                    var terminalDelay = Stopwatch.GetElapsedTime(cancelAt, terminalAt);
                    Require(terminalDelay >= TimeSpan.FromSeconds(2), $"cancel ended after {terminalDelay} without waiting for its independent timeout");
                }
                else
                    await ReplyAsync(cancelConnection, scenario == Scenario.CancelError ? 500 : 200, ct);

                if (scenario == Scenario.LinkCancelAfterFallback)
                    Require(!newEndpoint.Pending(), "cancel also contacted the newly announced endpoint");
                break;
            }
        }

        var result = await terminal.Task.WaitAsync(ct);
        Require((string?)result["state"] == expectedState, $"{scenario}: unexpected terminal event {result}");
        if (expectedState == "failed")
            Require((string?)result["reason"] == "cancelled", $"{scenario}: cancellation result was replaced");
        Require(!server.Pending(), $"{scenario}: unexpected extra request");
    }

    static void Remember(LocalSendEngine engine, int port, string protocol)
    {
        var info = new JsonObject { ["fingerprint"] = Fingerprint, ["port"] = port, ["protocol"] = protocol };
        typeof(LocalSendEngine).GetMethod("Remember", PrivateInstance)!.Invoke(engine, [info, IPAddress.Loopback]);
    }

    static async Task<(TcpClient Connection, string Target, string Body)> ReadAsync(TcpListener server, CancellationToken ct)
    {
        var connection = await server.AcceptTcpClientAsync(ct);
        try
        {
            using var reader = new StreamReader(connection.GetStream(), Encoding.ASCII, leaveOpen: true);
            var request = (await reader.ReadLineAsync(ct))?.Split(' ');
            Require(request is ["POST", _, "HTTP/1.1"], "expected an HTTP/1.1 POST");
            var length = 0;
            while (await reader.ReadLineAsync(ct) is { Length: > 0 } header)
                if (header.StartsWith("Content-Length:", StringComparison.OrdinalIgnoreCase))
                    length = int.Parse(header["Content-Length:".Length..]);
            var body = new char[length];
            Require(await reader.ReadBlockAsync(body, ct) == length, "incomplete fixture request");
            return (connection, request![1], new string(body));
        }
        catch
        {
            connection.Dispose();
            throw;
        }
    }

    static Task ReplyAsync(TcpClient connection, int status, CancellationToken ct, string body = "") =>
        connection.GetStream().WriteAsync(Encoding.ASCII.GetBytes(
            $"HTTP/1.1 {status} Fixture\r\nContent-Length: {body.Length}\r\nConnection: close\r\n\r\n{body}"), ct).AsTask();

    static void Require(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
    }
}
