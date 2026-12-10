// SPDX-License-Identifier: GPL-2.0-only
// Local ADI adapter. Apple HTTP/SRP stays in the pinned WirDrop login process.
import core.sys.posix.sys.stat : umask;
import provision.adi;
import slf4d : configureLoggingProvider;
import std.base64 : Base64;
import std.conv : to;
import std.getopt : getopt;
import std.json;
import std.stdio;
import std.string : split, strip;

int main(string[] args) {
    umask(0x3f);
    configureLoggingProvider(null);
    string libraries, data, identifier;
    getopt(args, "libraries", &libraries, "data", &data, "identifier", &identifier);
    if (!libraries.length || !data.length || !identifier.length) {
        stderr.writeln("anisette-linux requires --libraries, --data and --identifier");
        return 1;
    }
    ADI adi;
    try {
        adi = new ADI(libraries);
        adi.provisioningPath = data;
        adi.identifier = identifier;
    } catch (Exception error) {
        writeln(JSONValue(["error": JSONValue("Cannot load local Apple ADI libraries: " ~ error.msg)]));
        stdout.flush();
        return 1;
    }
    // Only this private pipe can reach the helper. Provisioning values are never
    // printed to a UI, a network listener, or an application log.
    string line;
    while ((line = stdin.readln()) !is null) {
        JSONValue answer;
        try {
            if (line.length > 65536) throw new Exception("ADI command is too large");
            auto fields = line.strip().split();
            if (fields.length == 1 && fields[0] == "otp") {
                auto otp = adi.requestOTP(cast(ulong) -2);
                answer = JSONValue(["md": JSONValue(Base64.encode(otp.oneTimePassword)),
                                    "mdm": JSONValue(Base64.encode(otp.machineIdentifier))]);
            } else if (fields.length == 2 && fields[0] == "provision-start") {
                auto session = adi.startProvisioning(cast(ulong) -2, Base64.decode(fields[1]));
                answer = JSONValue(["cpim": JSONValue(Base64.encode(session.clientProvisioningIntermediateMetadata)),
                                    "session": JSONValue(session.session)]);
            } else if (fields.length == 4 && fields[0] == "provision-end") {
                adi.endProvisioning(fields[1].to!uint, Base64.decode(fields[2]), Base64.decode(fields[3]));
                answer = JSONValue(["ok": JSONValue(true)]);
            } else {
                throw new Exception("Unknown ADI command");
            }
        } catch (Exception error) {
            answer = JSONValue(["error": JSONValue(error.msg)]);
        }
        writeln(answer);
        stdout.flush();
    }
    return 0;
}
