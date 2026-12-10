// SPDX-License-Identifier: GPL-2.0-only
using System.Buffers.Binary;
using System.Globalization;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;

namespace NekoDrop;

static class LinuxNetwork
{
    internal readonly record struct Candidate(string Interface, string Address, int Prefix, long Metric, bool Physical);

    internal static Dictionary<string, long> DefaultRoutes(IEnumerable<string> lines)
    {
        var result = new Dictionary<string, long>(StringComparer.Ordinal);
        foreach (var line in lines)
        {
            var fields = line.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
            if (fields.Length < 8 || fields[1] != "00000000" || fields[7] != "00000000" ||
                !int.TryParse(fields[3], NumberStyles.HexNumber, CultureInfo.InvariantCulture, out int flags) || (flags & 1) == 0 ||
                !long.TryParse(fields[6], out long metric) || metric < 0) continue;
            if (!result.TryGetValue(fields[0], out long previous) || metric < previous) result[fields[0]] = metric;
        }
        return result;
    }

    internal static Candidate? Select(IEnumerable<Candidate> candidates, string? peerHint = null)
    {
        var rows = candidates.Where(row => row.Prefix is >= 1 and <= 32 &&
            IPAddress.TryParse(row.Address, out var ip) && ip.AddressFamily == AddressFamily.InterNetwork &&
            !IPAddress.IsLoopback(ip)).ToArray();
        if (IPAddress.TryParse(peerHint, out var peer) && peer.AddressFamily == AddressFamily.InterNetwork)
        {
            uint destination = BinaryPrimitives.ReadUInt32BigEndian(peer.GetAddressBytes());
            var matched = rows.Where(row => {
                uint mask = uint.MaxValue << (32 - row.Prefix);
                uint address = BinaryPrimitives.ReadUInt32BigEndian(IPAddress.Parse(row.Address).GetAddressBytes());
                return (address & mask) == (destination & mask);
            }).OrderByDescending(row => row.Prefix).ThenByDescending(row => row.Physical).ThenBy(row => row.Metric).ToArray();
            if (matched.Length > 0) return matched[0];
        }
        // Physical LANs take priority over Docker/VPN adapters. Among connected
        // LANs use the kernel route metric, not interface enumeration order.
        return rows.OrderByDescending(row => row.Physical).ThenBy(row => row.Metric)
            .ThenBy(row => row.Interface, StringComparer.Ordinal).Cast<Candidate?>().FirstOrDefault();
    }

    public static (string Address, int Prefix)? LocalAddress(string? peerHint = null)
        => LocalCandidate(peerHint) is { } selected ? (selected.Address, selected.Prefix) : null;

    public static Candidate? LocalCandidate(string? peerHint = null)
    {
        Dictionary<string, long> routes;
        try { routes = DefaultRoutes(File.ReadAllLines("/proc/net/route")); }
        catch (IOException) { routes = []; }
        var candidates = new List<Candidate>();
        try
        {
            foreach (var nic in NetworkInterface.GetAllNetworkInterfaces())
            {
                if (nic.OperationalStatus != OperationalStatus.Up ||
                    nic.NetworkInterfaceType is NetworkInterfaceType.Loopback or NetworkInterfaceType.Tunnel) continue;
                try
                {
                    bool physical = Directory.Exists("/sys/class/net/" + nic.Name + "/device");
                    foreach (var ip in nic.GetIPProperties().UnicastAddresses)
                    {
                        if (ip.Address.AddressFamily != AddressFamily.InterNetwork || IPAddress.IsLoopback(ip.Address)) continue;
                        var bytes = ip.Address.GetAddressBytes();
                        if (bytes[0] == 0 || bytes[0] == 169 && bytes[1] == 254) continue;
                        candidates.Add(new(nic.Name, ip.Address.ToString(), ip.PrefixLength,
                            routes.GetValueOrDefault(nic.Name, long.MaxValue), physical));
                    }
                }
                catch (NetworkInformationException) { }
            }
        }
        catch (NetworkInformationException) { }
        return Select(candidates, peerHint);
    }

    public static int SelfTest()
    {
        Candidate[] candidates = [new("ethernet", "10.0.0.2", 30, 20100, true),
            new("wifi", "192.168.34.208", 24, 600, true), new("docker", "172.17.0.1", 16, 0, false)];
        if (Select(candidates)?.Interface != "wifi" || Select(candidates, "10.0.0.1")?.Interface != "ethernet" ||
            Select(candidates, "192.168.34.14")?.Interface != "wifi" || Select([]) is not null) return 1;
        var routes = DefaultRoutes(["Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT",
            "wifi 00000000 0122A8C0 0003 0 0 600 00000000 0 0 0", "wifi 00000000 0122A8C0 0003 0 0 700 00000000 0 0 0",
            "ethernet 00000000 0100000A 0003 0 0 20100 00000000 0 0 0", "bad 00000000 0 0000 0 0 1 00000000"]);
        if (routes.Count != 2 || routes["wifi"] != 600 || routes["ethernet"] != 20100) return 1;
        Console.WriteLine("PASS multi-interface LAN selection, default metrics, peer subnet and virtual adapter fallback");
        return 0;
    }
}
