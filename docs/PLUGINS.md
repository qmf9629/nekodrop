# nekodrop modules: reference

This is the reference for the module format, the bridge protocol and the store.
For a step-by-step guide (中文 / English) start with [MODULE-GUIDE.md](MODULE-GUIDE.md).

## Linux client

The native Qt client exposes **Settings → Plugins and store**. It validates the
shared upstream manifest, shows the package hash and permissions, then installs
for the current user. Installed packages start disabled. The online catalog
uses the same upstream ECDSA keys; custom GitHub sources remain unreviewed.
Theme downloads use the same signed catalog and package hash checks. Empty
catalogs are shown explicitly.

Linux runs each module inside mandatory bubblewrap user/mount/PID/IPC/network
namespaces. Capabilities are cleared, no-new-privileges and seccomp are inherited
by children, and namespace creation plus host-wide socket families are blocked.
The host home, desktop/system D-Bus and display sockets are not mounted. Failure
to create the sandbox stops the module; there is no unsandboxed fallback.
Some Ubuntu AppArmor policies also deny capabilities while setting up an
unprivileged network namespace. An administrator must permit the sandbox's
namespace use on such systems. The app does not change that host policy.
CI enables user namespace integration tests only on its disposable runners.

Only the package and system runtime are readable. The module may write its own
data and folders the user explicitly selected. Folder setting defaults must be
empty. Selected send files are copied into a private read-only mount; adjacent
host files are not exposed. Receives go to a separate staging folder and are
published without overwriting only after the user approves that request.
Global automatic acceptance and relay rules do not apply to module requests.
Secret settings use AES-GCM and the desktop Secret Service; no plaintext fallback
is provided.

Networking uses a pinned slirp4netns, nft rules inside the module namespace,
and declared inbound port forwards bound only to the active LAN address.
Host services, gateway aliases and link-local metadata addresses are blocked.
LAN destinations are limited to connected subnets; public internet access needs
its separate permission. **This is NAT networking:** the module sees
10.0.2.100, and multicast discovery or protocols that advertise their own
address still need Linux-specific adaptation. This does not yet provide full
network compatibility for arbitrary Windows modules.

Python modules keep the common entry. Native modules need a Linux ELF entry; a
Windows-only executable is refused. A cross-platform manifest may keep its
Windows entry and add an override:

~~~json
"entry": {
  "type": "exe", "program": "windows/bridge.exe",
  "linux": { "type": "exe", "program": "linux/bridge", "args": [] }
}
~~~

Packages live in $XDG_DATA_HOME/nekodrop/plugin-packages/<id>; writable module
data remains in nekodrop/plugins/<id>, settings in nekodrop/module-settings.
Uninstall removes the package while retaining its data and settings.

~~~bash
nekodrop --pack-plugin docs/plugins/folder-drop --output folder-drop.nekoplugin
nekodrop --validate-plugin folder-drop.nekoplugin
~~~

The local validation includes a real sandboxed Folder Drop send/receive,
explicit acceptance with automatic acceptance disabled, host-service denial,
descendant cleanup, malformed archives and encrypted settings. Physical network
modules still require their own interoperability tests.

中文概要：AirDrop 及其附属组件是核心，其余都是模块。nekodrop 自带的模块和第三方模块用**同一个 `plugin.json` 格式**。第三方模块打包成 `.nekoplugin`（zip + `plugin.json`），以独立进程运行，用下面的 JSON 行协议和 nekodrop 通信；它能做什么由 `permissions` 决定，nekodrop 会强制执行。手把手的教程见 [MODULE-GUIDE.md](MODULE-GUIDE.md)。

## Kinds of modules

| | Where it comes from | How it runs |
|---|---|---|
| nekodrop's own (Quick Share, Huawei Share, Xiaomi Share, LocalSend, MTA, relay, Clash, themes, device views, drag float window, Finder-style window) | Built into nekodrop.exe, one `plugin.json` each in [`app/client/modules`](../app/client/modules) with `"builtin": true`. The setup installs all their files; **Settings → Plugins** turns them on or off. A new install has only AirDrop; an update keeps what was on. | In nekodrop, or as nekodrop's own workers |
| Third-party | A `.nekoplugin`: from **Settings → Store** (the reviewed official store, or a source the user added), from a file, or by double-clicking it | Its own process, on the bridge protocol below, limited to its permissions |

Categories: `ui` Interface, `protocol` Protocols, `account` Accounts,
`integration` Integrations, `tool` Tools. A third-party `protocol` module shows
on the Sharing & relay page of Settings, beside Quick Share and LocalSend, with its
switch and its settings; other modules show their settings under their entry
on the Plugins page.

## Package

A `.nekoplugin` is a zip. At its root:

```
plugin.json      the manifest
bridge.py        the entry (or an .exe)
...              anything else the module needs
```

`scripts\pack-plugin.ps1 <folder>` makes one; so does the store's **Submit**
button. The sample in [`docs/plugins/folder-drop`](plugins/folder-drop) is a
complete module that needs no network: start from it.

## plugin.json

```json
{
  "api": 2,
  "id": "org.example.myshare",
  "name": { "en": "My Share", "zh": "我的互传" },
  "description": { "en": "…", "zh": "…" },
  "version": "1.0.0",
  "kind": "transport",
  "category": "protocol",
  "minNekodrop": "2.7.4",
  "entry": { "type": "python", "script": "bridge.py", "args": [] },
  "permissions": ["lan", "send-files", "receive-files", "notify"],
  "firewall": ["tcp:49152-49160", "udp:5683"],
  "settings": [
    { "key": "port", "type": "number", "label": { "en": "Port", "zh": "端口" }, "default": 49152, "min": 1024, "max": 65535 }
  ],
  "publisher": "Example",
  "homepage": "https://example.org"
}
```

| Field | Rules |
|---|---|
| `api` | `2` for this format. Left out means `1`, the format of 2.7.5-beta-1: such a module may still send and receive files but has no calls and no permission checks beyond that. The store accepts only api 2. |
| `id` | 3–64 characters of `a-z 0-9 . -`, reverse-DNS style. The install folder is named after it. `org.nekodrop.` is reserved for nekodrop's own modules (`org.nekodrop.sample.` excepted). |
| `name`, `description` | A string, or texts by language (`en`, `zh`, `zh-Hant`, `ja`, `ko`, `fr`, `es`). English is the fallback. |
| `version`, `minNekodrop` | `1.2` to `1.2.3.4`. A module is not loaded by an older nekodrop. |
| `kind` | `transport` (a share protocol). nekodrop's own modules may also be `ui`, `account` or `integration`. |
| `category` | One of the categories above; `protocol` when left out. |
| `entry.type` | `python`: `entry.script` runs in nekodrop's bundled Python 3.12 (`python -I -X utf8 -u`). `exe`: `entry.program` is started directly. The file must be inside the package. |
| `entry.args` | Extra arguments, placed before nekodrop's own. |
| `permissions` | What the module may do through nekodrop (below). Shown to the user, in plain words, before installing. Unknown names are refused. |
| `firewall` | Up to 8 `tcp:` / `udp:` ports or ranges, 1024–65535; needs `lan`. For an `.exe` module the store adds inbound rules for that program, local subnet only, and removes them on uninstall. A Python module runs in nekodrop's Python, which already takes the local subnet. |
| `settings` | Up to 20 options nekodrop shows in Settings (below). |
| `requires` | Ids of modules it needs (reserved). |

Only nekodrop's own manifests may use `"builtin": true`, `"module"` (its name
in `modules.json`), `"files"` (its top-level names in the install folder),
`"@key"` texts (a nekodrop UI string) and leave out `entry`.

`python -I` does not put the script's folder on `sys.path`: add it yourself
(`sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))`) if the module
has its own Python files. Bundle pure-Python dependencies in the package.

### Permissions

| Permission | Lets the module | Without it |
|---|---|---|
| `lan` | have inbound firewall rules for its `firewall` ports | rules are not added; a `firewall` list is refused |
| `send-files` | show devices and be sent files (events `peer`, `peer_gone`, `send`) | those events are dropped |
| `receive-files` | ask to deliver files (events `asked`, `incoming`, `stored`, `lost`) | those events are dropped |
| `notify` | call `notify`: a Windows notification under its name (at most one per 3 s) | the call is refused |
| `open-url` | call `open_url`: an `http`/`https` link, opened only after the user agrees each time | the call is refused |
| `clipboard` | call `clipboard`: put text on the clipboard; nekodrop tells the user it did | the call is refused |

| `internet` | reach the internet (the sandbox's `internetClient` capability) | only the local network, if any |

### The sandbox

Every third-party module runs in its own Windows **AppContainer**, the sandbox
UWP apps use, so permissions hold for the whole program, not only for what it
asks nekodrop to do:

* **Files**: it can read its own package and nekodrop's Python (Setup makes the
  install folder readable to AppContainers) and write only its `--data` folder,
  the save folder when it has `receive-files`, and folders the user picked for it
  in a `folder` setting. Nothing else in the user's profile is open to it.
* **Network**: none by default. A share protocol (`send-files` / `receive-files`)
  or `lan` gets the local network (`privateNetworkClientServer`); `internet` gets
  the internet (`internetClient`). Its firewall rules name its container, so they
  apply to it alone. Loopback to the PC itself is closed.
* **Lifetime**: it runs in a job object that ends it and every process it started
  when nekodrop stops it or exits.

If the sandbox cannot be made, the module does not start (the log says why);
there is no fallback without it. Uninstalling removes the container profile;
the `--data` folder stays.

### Settings

```json
"settings": [
  { "key": "fast", "type": "switch", "label": "Fast mode", "default": true },
  { "key": "name", "type": "text", "label": "Shown name", "maxLength": 40 },
  { "key": "port", "type": "number", "label": "Port", "default": 5000, "min": 1024, "max": 65535 },
  { "key": "mode", "type": "choice", "label": "Mode",
    "options": [ { "value": "lan", "label": "LAN" }, { "value": "cloud", "label": { "en": "Cloud", "zh": "云端" } } ] },
  { "key": "outbox", "type": "folder", "label": "Folder", "hint": "Empty: the default folder" },
  { "key": "token", "type": "secret", "label": "Access token" }
]
```

`key`: 1–32 of `A-Z a-z 0-9 _`, starting with a letter. `label` is required,
`hint` optional (both a string or texts by language). `default` must fit the
type and range; without it: `false`, `min` or 0, the first option, or `""`.
`text` and `secret` take `maxLength` (1–2000, default 200); a `folder` is at
most 260 characters. nekodrop keeps the values per user in
`%LocalAppData%
ekodrop\module-settings\<id>.json`, one file per module, and
sends them in `config` when the module starts; a change restarts the module.
A `secret` (a password or token) shows as a password box and is stored
encrypted for the Windows user (DPAPI); the module gets it in plain text in
`config`.

## The bridge protocol

nekodrop starts the entry with:

```
--address <this PC's LAN IPv4> --name <device name> --folder <save folder> --prefix <subnet prefix length> --data <the module's own folder>
```

and restarts it when any of those or the module's settings change. It runs only
while the module is on and the PC has a LAN address. One JSON object per line,
UTF-8. `--data` is `%LocalAppData%\nekodrop\plugins\<id>`, kept across updates.

**nekodrop → module (stdin)**

| `do` | Fields | Meaning |
|---|---|---|
| `config` | `values` | Always the first line: the module's settings, every declared key. |
| `look` | `on` | Discover devices (a panel is open) or stop. |
| `send` | `id`, `peer`, `files` | Send these paths to the device `peer`. `id` names this send in your `send` events. |
| `answer` | `id`, `accept` | The user's answer to your `asked`. |
| `cancel` | `id` | Cancel a send or a receive. |
| `reply` | `seq`, `ok`, `error` | The answer to one of your calls. |
| `quit` | | Exit. nekodrop kills the process a second later. |

**module → nekodrop (stdout): events**

| `event` | Fields | Meaning | Needs |
|---|---|---|---|
| `peer` | `id`, `name`, `model` | A device to show, or an update to one. | `send-files` |
| `peer_gone` | `id` | The device left. | `send-files` |
| `send` | `id`, `state` (`sending`, `sent`, `declined`, `cancelled`, `failed`), `done`, `total`, `reason` | Progress and result of a `send`. | `send-files` |
| `asked` | `id`, `sender`, `model`, `files` (`[{name, type}]`), `total`, `waits` | Someone wants to send: nekodrop asks the user. | `receive-files` |
| `incoming` | `id`, `done`, `total` | Receive progress in bytes. | `receive-files` |
| `stored` | `id`, `names` | Done: these files are in the save folder you were given. | `receive-files` |
| `lost` | `id`, `reason` | The receive ended without files (`declined`, `cancelled`, or a message). | `receive-files` |

**module → nekodrop (stdout): calls**

`{"call": "<name>", "seq": <number>, …}`; nekodrop answers with
`{"do": "reply", "seq": <number>, "ok": true}` or `"ok": false, "error": "…"`.

| `call` | Fields | Needs |
|---|---|---|
| `notify` | `title` (≤ 64), `text` (≤ 256) | `notify` |
| `open_url` | `url` (http/https, ≤ 2048) | `open-url` |
| `clipboard` | `text` (≤ 64 KB) | `clipboard` |

Write logs to stderr: they go to nekodrop's log, prefixed with the module id.

What nekodrop does to keep modules apart:

* Ids you send are yours alone: nekodrop prefixes them (`plugin:<id>:…` for
  devices, `pluginreq:<id>:…` for requests) and takes the prefix off again in
  its commands, so a module never sees or affects another protocol's devices.
* Only the events above pass, and only with their permission; anything else
  (AirDrop's own events among them) is dropped. `address` and `folder` fields
  are dropped too.
* Requests from modules are never accepted automatically, remembered by name or
  relayed: the user answers each one.

## Installing, removing, trust

* Before installing, nekodrop shows the module's name, version, publisher,
  program, ports, permissions and SHA-256, and whether it was reviewed, then
  asks for administrator rights (UAC). The elevated step copies the file first,
  checks it against the SHA-256 the user saw, unpacks it only inside
  `{app}\plugins\<id>\` and adds the firewall rules.
* Installing from a file has no review step: any valid module installs once the
  user agrees, marked **not reviewed**. Permissions apply to every module.
* Uninstalling deletes the folder and its firewall rules (not `--data`).
  Turning a module off only stops it, without administrator rights.
* nekodrop restarts after an install or uninstall. It keeps the radio.

## The online store

**Settings → Store** lists:

1. **The official store**: the [`nekodrop-store`](https://github.com/zheznanohana/nekodrop-store)
   repository. A module gets there only through a pull request the maintainer
   reviews and merges; CI then builds the package, pins its SHA-256 and signs
   `index.json`. nekodrop checks that signature (ECDSA P-256; two keys are
   built into nekodrop, the one CI signs with and an offline backup, so the
   signing key can be replaced without stranding older clients), so a mirror can
   serve the bytes but cannot change the list.
   Entries are marked **reviewed**.
2. **Sources the user added**: any GitHub repository. With `plugin.json` at its
   root it is one module (the `.nekoplugin` of its latest release, checked
   against GitHub's SHA-256 digest of that asset); with `index.json` at its root
   it is a catalog. Marked **not reviewed**.

### index.json

```json
{
  "format": 1,
  "plugins": [
    {
      "manifest": { "…": "the module's plugin.json" },
      "download": "https://github.com/…/org.example.myshare-1.0.0.nekoplugin",
      "sha256": "…64 hex…",
      "size": 123456,
      "repo": "owner/name"
    }
  ],
  "themes": [
    {
      "type": "theme",
      "id": "sakura",
      "name": "Sakura",
      "author": "someone",
      "version": "1.0",
      "preview": "https://raw.githubusercontent.com/…/themes/sakura/preview.png",
      "download": "https://raw.githubusercontent.com/…/themes/sakura/sakura.nekotheme",
      "sha256": "…64 hex…",
      "size": 12345
    }
  ]
}
```

nekodrop downloads the package (GitHub first, then the updater's mirrors),
checks size and SHA-256, and installs it only if the `plugin.json` inside has
the listed id and version.

`themes` lists `.nekotheme` packages ([THEMES.md](THEMES.md)); they appear
under **Themes** in the store, with the preview image, and install per user
without administrator rights after the same size and SHA-256 check (the theme
id inside must match). An entry in `plugins` with a `type` other than
`"plugin"`, or in `themes` with a `type` other than `"theme"`, is skipped, so a
later kind of entry does not break older versions.

### Getting a module into the official store

1. **A pull request with the source**: add `plugins/<id>/` (the module folder)
   to `nekodrop-store`.
2. **A pull request with a mapping**: keep the module in your own repository
   and add `mappings/<id>.json` (`{"repo": "owner/name", "tag": "v1.0.0",
   "asset": "<file>.nekoplugin", "sha256": "…"}`). Each new version is a new
   pull request, so every version is reviewed.
3. **From the app**: Settings → Store → **Submit to the store…** checks and
   packs the module, opens the store's submission form with its id, version and
   SHA-256 filled in, and shows the file to drop into it. The store's CI turns
   the submission into a pull request.

In every case the maintainer reviews and merges; nothing is listed before that.

### Getting a theme into the official store

A pull request adding `themes/<id>/` to `nekodrop-store`: `<id>.nekotheme`
(the id from its `theme.json`, which also needs `author`) and a
`preview.png` / `.jpg` / `.webp` of at most 2 MB. Run
`nekodrop.exe --validate-theme <id>.nekotheme` first. A theme may contain only
`theme.json`, `styles.xaml`, images in `assets/` and fonts in `fonts/`; the
store's CI refuses anything else.
