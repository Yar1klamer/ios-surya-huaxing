#!/usr/bin/env python3
"""Verify local POCO radio firmware against the HCI response and known images.

Read only. No firmware, addresses, NVM contents or identity data are exported.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct


FILES = {
    'image/crbtfw21.tlv': (230260, '95630e0e36467a2eb00e0bbcfcc90333687014d797ca5f307cf1ce76a5667d35'),
    'image/crnv21.bin': (4710, 'b803e66675b06e4a18ffa0c41611e4792ee62c362e6d12f23610e53b2b9be08a'),
    'wlanmdsp.mbn': (3983056, '74a3040c1399b99abeed4b60e87af72682c3395f29fb1c2155e930d655bfcd8e'),
    'bdwlan.bin': (26328, '902d380c3a59f5af480d5e4f748a5b577dadcb99b602d27a54ddc88724fe8fd9'),
    'bdf_j20g.bin': (26328, '6927df835c8be67012d3f2c190eb79c62bb6336d10454fe645ae7fd09034586d'),
}


def version(event):
    """Decode the WCN3990 vendor event followed by an optional command completion."""
    if event[:5] != bytes.fromhex('04 ff 0e 00 02') or len(event) < 17:
        raise ValueError('incomplete WCN3990 version event')
    if event[17:] not in (b'', bytes.fromhex('04 0e 04 01 00 00 00')):
        raise ValueError('unexpected command completion')
    product, patch, rom, soc = struct.unpack_from('<IHHI', event, 5)
    if (product, rom, soc) != (10, 0x0201, 0x40010214):
        raise ValueError('unverified Bluetooth controller, refusing firmware selection')
    return dict(product=product, patch=patch, rom=rom, soc=soc)


def validate_bt(controller, patch, nvm):
    for blob, kind in [(patch, 1), (nvm, 4)]:
        if len(blob) < 28 or blob[0] != kind or int.from_bytes(blob[1:4], 'little') != len(blob) - 4:
            raise ValueError('invalid Bluetooth TLV type or size')
    size, code = struct.unpack_from('<II', patch, 4)
    if size != code + 24 or size + 256 != len(patch) - 4:
        raise ValueError('unexpected patch layout')
    product, rom, revision = struct.unpack_from('<HHH', patch, 16)
    if (product, rom) != (controller['product'], controller['rom']):
        raise ValueError('firmware does not match HCI product and ROM')
    return revision


def validate_wlan(blob):
    if len(blob) < 52 or blob[:7] != b'\x7fELF\x01\x01\x01' or struct.unpack_from('<H', blob, 18)[0] != 164:
        raise ValueError('expected a little-endian Hexagon ELF32')
    offset = struct.unpack_from('<I', blob, 28)[0]
    stride, count = struct.unpack_from('<HH', blob, 42)
    if stride != 32 or not 1 <= count <= 64 or offset < 52 or offset + count * stride > len(blob):
        raise ValueError('invalid WLAN program headers')
    segments = 0
    for i in range(count):
        kind, start, va, pa, size, mem, flags, align = struct.unpack_from('<8I', blob, offset + i * stride)
        if start + size > len(blob):
            raise ValueError('WLAN segment outside image')
        if kind == 1:
            if size > mem or pa + mem > 2**32 or va + mem > 2**32:
                raise ValueError('WLAN segment address or length overflow')
            segments += 1
    if not segments:
        raise ValueError('no WLAN load segments')
    return segments


def inspect(root, event):
    controller = version(event)
    data = {}
    for name, (size, digest) in FILES.items():
        path = root / name
        # Optional comparison fixture only. Do not substitute generic data.
        if name == 'bdwlan.bin' and not path.exists():
            continue
        if path.stat().st_size != size:
            raise ValueError('wrong size for ' + name)
        data[name] = path.read_bytes()
        if sha256(data[name]).hexdigest() != digest:
            raise ValueError('unverified digest for ' + name)
    revision = validate_bt(controller, data['image/crbtfw21.tlv'], data['image/crnv21.bin'])
    segments = validate_wlan(data['wlanmdsp.mbn'])
    return dict(bluetooth=controller, candidate_patch=revision, wlan_load_segments=segments,
                board_candidate='bdf_j20g.bin', board_selection='await Surya WLFW capabilities and MSA',
                board_verified=True, firmware_uploaded=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('response', type=Path, help='hex output of surya-bt-version.sh')
    args = parser.parse_args()
    print(json.dumps(inspect(args.directory, bytes.fromhex(args.response.read_text())), indent=2))
