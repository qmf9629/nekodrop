// SPDX-License-Identifier: GPL-2.0-only
using System.Text.Json.Nodes;

namespace NekoDrop;

static class LinuxReceivePolicy
{
    public static bool Accept(Settings settings, string protocol, JsonObject request)
    {
        if ((string?)request["event"] != "asked" || protocol.StartsWith("plugin:", StringComparison.Ordinal)) return false;
        if (settings.AutoAcceptMode == "everyone" || !settings.Ask) return true;
        // Only the native AirDrop engine validates signed Apple contact records.
        // A similarly named flag from a LAN/plugin sender cannot opt itself in.
        bool contact = request["contact"] is JsonValue value && value.TryGetValue<bool>(out var known) && known;
        if (settings.AutoAcceptMode == "contacts" && protocol == "airdrop" && contact) return true;
        var sender = (string?)request["sender"];
        var model = (string?)request["model"] ?? "";
        return !string.IsNullOrEmpty(sender) && !sender.Contains('|') && !model.Contains('|') &&
               settings.AlwaysAccept.Contains(sender + "|" + model, StringComparer.Ordinal);
    }

    public static int SelfTest()
    {
        var request = new JsonObject { ["event"] = "asked", ["sender"] = "Phone", ["model"] = "iPhone", ["contact"] = true };
        var settings = new Settings { AutoAcceptMode = "contacts" };
        if (!Accept(settings, "airdrop", request) || Accept(settings, "localsend", request) ||
            Accept(settings, "plugin:test", request)) return 1;
        request["contact"] = false;
        if (Accept(settings, "airdrop", request)) return 1;
        settings.AlwaysAccept = ["Phone|iPhone"];
        if (!Accept(settings, "airdrop", request)) return 1;
        request["sender"] = "phone";
        if (Accept(settings, "airdrop", request)) return 1;
        settings.Ask = false;
        if (!Accept(settings, "localsend", request) || Accept(settings, "plugin:test", request)) return 1;
        Console.WriteLine("PASS receive policy: signed Apple contacts, exact name/model opt-in, plugin confirmation");
        return 0;
    }
}
