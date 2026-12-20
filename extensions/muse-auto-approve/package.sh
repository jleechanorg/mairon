#!/usr/bin/env bash
# Build a local zip of the Muse Auto-Approve unpacked extension.
set -euo pipefail
cd "$(dirname "$0")"
VERSION="$(node -p "require('./manifest.json').version")"
OUT_DIR="${1:-dist}"
mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/muse-auto-approve-${VERSION}.zip"
rm -f "$OUT"
node --test test/*.test.js
if command -v zip >/dev/null 2>&1; then
  zip -qr "$OUT" manifest.json payment-hold.js approval-runtime.js shared.js nudge.js content.js bridge.js popup.html popup.js icons README.md
else
  node -e '
    const fs = require("fs"), path = require("path"), zlib = require("zlib");
    // minimal store+deflate zip writer
    const files = [];
    const walk = (p) => { for (const e of fs.readdirSync(p, {withFileTypes:true})) { const f = path.join(p, e.name); e.isDirectory() ? walk(f) : files.push(f); } };
    for (const f of ["manifest.json","payment-hold.js","approval-runtime.js","shared.js","nudge.js","content.js","bridge.js","popup.html","popup.js","README.md"]) files.push(f);
    walk("icons");
    const crcTable = [...Array(256)].map((_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
    const crc32 = (buf) => { let c = 0xffffffff; for (const b of buf) c = crcTable[(c ^ b) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
    const parts = [], central = []; let off = 0;
    for (const f of files) {
      const data = fs.readFileSync(f); const comp = zlib.deflateRawSync(data); const name = Buffer.from(f);
      const crc = crc32(data);
      const lh = Buffer.alloc(30); lh.writeUInt32LE(0x04034b50,0); lh.writeUInt16LE(20,4); lh.writeUInt16LE(0,6); lh.writeUInt16LE(8,8);
      lh.writeUInt32LE(crc,14); lh.writeUInt32LE(comp.length,18); lh.writeUInt32LE(data.length,22); lh.writeUInt16LE(name.length,26);
      parts.push(lh, name, comp);
      const ch = Buffer.alloc(46); ch.writeUInt32LE(0x02014b50,0); ch.writeUInt16LE(20,4); ch.writeUInt16LE(20,6); ch.writeUInt16LE(8,10);
      ch.writeUInt32LE(crc,16); ch.writeUInt32LE(comp.length,20); ch.writeUInt32LE(data.length,24); ch.writeUInt16LE(name.length,28); ch.writeUInt32LE(off,42);
      central.push(ch, name); off += lh.length + name.length + comp.length;
    }
    const cd = Buffer.concat(central);
    const end = Buffer.alloc(22); end.writeUInt32LE(0x06054b50,0); end.writeUInt16LE(files.length,8); end.writeUInt16LE(files.length,10);
    end.writeUInt32LE(cd.length,12); end.writeUInt32LE(off,16);
    fs.writeFileSync(process.argv[1], Buffer.concat([...parts, cd, end]));
  ' "$OUT"
fi
echo "Packaged $OUT"
