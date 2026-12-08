// SPDX-License-Identifier: GPL-2.0-only
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;

namespace NekoDrop;

static class MtaTransportSelfTest
{
    public static async Task<int> RunAsync()
    {
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        using var key = ECDsa.Create(ECCurve.NamedCurves.nistP256);
        var request = new System.Security.Cryptography.X509Certificates.CertificateRequest("CN=localhost", key, HashAlgorithmName.SHA256);
        using var cert = request.CreateSelfSigned(DateTimeOffset.UtcNow.AddMinutes(-1), DateTimeOffset.UtcNow.AddDays(1));
        using var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var port = ((IPEndPoint)listener.LocalEndpoint).Port;
        var serving = Task.Run(async () =>
        {
            for (var attempt = 0; attempt < 2; attempt++)
            {
                using var client = await listener.AcceptTcpClientAsync(timeout.Token);
                await using var tls = new SslStream(client.GetStream());
                await tls.AuthenticateAsServerAsync(new SslServerAuthenticationOptions { ServerCertificate = cert }, timeout.Token);
                using var header = new MemoryStream();
                var one = new byte[1];
                while (!Encoding.ASCII.GetString(header.ToArray()).EndsWith("\r\n\r\n", StringComparison.Ordinal))
                {
                    if (header.Length > 32768 || await tls.ReadAsync(one, timeout.Token) == 0)
                        throw new IOException("Incomplete WebSocket upgrade");
                    header.WriteByte(one[0]);
                }
                if (attempt == 0)
                {
                    await tls.WriteAsync(Encoding.ASCII.GetBytes("HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"), timeout.Token);
                    continue;
                }
                var wsKey = Encoding.ASCII.GetString(header.ToArray()).Split("\r\n")
                    .Single(line => line.StartsWith("Sec-WebSocket-Key:", StringComparison.OrdinalIgnoreCase)).Split(':', 2)[1].Trim();
                var accept = Convert.ToBase64String(SHA1.HashData(Encoding.ASCII.GetBytes(wsKey + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")));
                await tls.WriteAsync(Encoding.ASCII.GetBytes($"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n"), timeout.Token);
                await tls.WriteAsync(new byte[] { 0x81, 2, (byte)'o', (byte)'k' }, timeout.Token);
            }
        }, timeout.Token);
        try
        {
            using var ws = await MtaEngine.ConnectWsWithRetryAsync(new Uri($"wss://127.0.0.1:{port}/websocket"), timeout.Token);
            var buffer = new byte[2];
            var count = 0;
            while (count < buffer.Length)
            {
                var received = await ws.ReceiveAsync(buffer.AsMemory(count), timeout.Token);
                count += received.Count;
                if (received.EndOfMessage) break;
            }
            if (count != 2 || Encoding.ASCII.GetString(buffer) != "ok") return 1;
            await serving;
            Console.WriteLine("PASS MTA fresh WebSocket retry after failed TLS HTTP upgrade");
            return 0;
        }
        finally
        {
            timeout.Cancel();
            listener.Stop();
            try { await serving; } catch (OperationCanceledException) { }
        }
    }
}
