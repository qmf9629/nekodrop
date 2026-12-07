#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Reuse the upstream manifest and signed catalog without Windows process code."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
target = ROOT / 'build/linux-plugins'
target.mkdir(parents=True, exist_ok=True)
source = (ROOT / 'app/client/Plugins.cs').read_text()
source = source.split('/// <summary>A third-party share protocol:')[0]
old = 'if (type == "exe" && !file.EndsWith(".exe", StringComparison.OrdinalIgnoreCase))'
assert old in source
# Linux native entries are checked for an ELF header by the package installer.
source = source.replace(old, 'if (type == "exe" && file.EndsWith(".exe", StringComparison.OrdinalIgnoreCase))')
source = source.replace('entry.program must be an .exe file', 'entry.program must be a Linux ELF executable')
source = source.replace('if (o["entry"] is JsonObject entry)\n        {',
                        'if (o["entry"] is JsonObject platformEntry)\n        {\n            var entry = platformEntry["linux"] as JsonObject ?? platformEntry;')
entry_path = r"file.Replace('/', '\\')"
assert entry_path in source
source = source.replace(entry_path, r"file.Replace('\\', '/')")
(target / 'PluginManifest.cs').write_text(source)
catalog = (ROOT / 'app/client/StoreCatalog.cs').read_text()
# Keep catalog signature validation and parsing shared. Bound response bodies
# before allocation as well as after decompression.
catalog = catalog.replace('await http.GetAsync(candidate);', 'await http.GetAsync(candidate, HttpCompletionOption.ResponseHeadersRead);')
catalog = catalog.replace('await resp.Content.ReadAsByteArrayAsync()', 'await ReadBounded(resp.Content, 4 * 1024 * 1024)')
marker = '    /// <summary>The text at a URL'
assert marker in catalog
catalog = catalog.replace(marker, '''    static async Task<byte[]> ReadBounded(HttpContent content, int limit)
    {
        using var input = await content.ReadAsStreamAsync();
        using var output = new MemoryStream();
        var buffer = new byte[81920];
        int count;
        while ((count = await input.ReadAsync(buffer)) > 0)
        {
            if (output.Length + count > limit) throw new IOException("Catalog too large");
            output.Write(buffer, 0, count);
        }
        return output.ToArray();
    }

''' + marker)
(target / 'StoreCatalog.cs').write_text(catalog)
print('Staged shared plugin manifest and signed store catalog')
