# -*- coding: utf-8 -*-
"""WireGuard key generation (X25519, RFC 7748) in pure Python + client config builder."""
import base64
import os

_P = 2 ** 255 - 19
_A24 = 121665


def x25519(k, u):
    k = bytearray(k)
    k[0] &= 248
    k[31] &= 127
    k[31] |= 64
    kk = int.from_bytes(k, "little")
    x1 = int.from_bytes(u, "little") & ((1 << 255) - 1)
    x2, z2, x3, z3, swap = 1, 0, x1, 1, 0
    for t in range(254, -1, -1):
        kt = (kk >> t) & 1
        swap ^= kt
        if swap:
            x2, x3 = x3, x2
            z2, z3 = z3, z2
        swap = kt
        a = (x2 + z2) % _P
        aa = a * a % _P
        b = (x2 - z2) % _P
        bb = b * b % _P
        e = (aa - bb) % _P
        c = (x3 + z3) % _P
        d = (x3 - z3) % _P
        da = d * a % _P
        cb = c * b % _P
        x3 = (da + cb) ** 2 % _P
        z3 = x1 * ((da - cb) ** 2) % _P
        x2 = aa * bb % _P
        z2 = e * (aa + _A24 * e) % _P
    if swap:
        x2, x3 = x3, x2
        z2, z3 = z3, z2
    return (x2 * pow(z2, _P - 2, _P) % _P).to_bytes(32, "little")


def gen_keypair():
    """Return (private_b64, public_b64) in WireGuard format."""
    priv = bytearray(os.urandom(32))
    priv[0] &= 248
    priv[31] &= 127
    priv[31] |= 64
    pub = x25519(bytes(priv), (9).to_bytes(32, "little"))
    return base64.b64encode(bytes(priv)).decode(), base64.b64encode(pub).decode()


def gen_psk():
    return base64.b64encode(os.urandom(32)).decode()


def client_config(priv, address, server_pub, endpoint, allowed, psk="", dns=""):
    lines = ["[Interface]", "PrivateKey = " + priv, "Address = " + address]
    if dns:
        lines.append("DNS = " + dns)
    lines += ["", "[Peer]", "PublicKey = " + server_pub]
    if psk:
        lines.append("PresharedKey = " + psk)
    lines += ["Endpoint = " + endpoint, "AllowedIPs = " + allowed, "PersistentKeepalive = 25", ""]
    return "\n".join(lines)
