"""AES for the backup checker, from macOS's CommonCrypto (part of libSystem) through ctypes.

Two operations: unwrapping a key (RFC 3394) and decrypting a file (AES-CBC with a zero IV, as in iPhone backups).
"""
from __future__ import annotations

import ctypes
import errno
from ctypes import POINTER, byref, c_char_p, c_size_t, c_uint32, c_void_p
from typing import NamedTuple, Optional

CHUNK = 1 << 20
_BLOCK = 16
_IV_WRAP = b"\xa6" * 8                                  # RFC 3394, section 2.2.3.1
# <CommonCrypto/CommonCryptor.h>, <CommonCrypto/CommonSymmetricKeywrap.h>
_DECRYPT, _AES, _CBC_NO_PADDING, _WRAP_AES = 1, 0, 0, 1

_lib = ctypes.CDLL(None)
_lib.CCSymmetricKeyUnwrap.argtypes = [c_uint32, c_char_p, c_size_t, c_char_p, c_size_t, c_char_p, c_size_t,
                                      c_void_p, POINTER(c_size_t)]
_lib.CCCryptorCreate.argtypes = [c_uint32, c_uint32, c_uint32, c_char_p, c_size_t, c_char_p, POINTER(c_void_p)]
_lib.CCCryptorUpdate.argtypes = [c_void_p, c_char_p, c_size_t, c_void_p, c_size_t, POINTER(c_size_t)]
_lib.CCCryptorRelease.argtypes = [c_void_p]


class CryptoError(Exception):
    """The data can't be decrypted at all (not whole AES blocks, unusable key)."""


class TempFileError(Exception):
    """The decrypted copy can't be written. Says nothing about the file being checked."""

    def __init__(self, e: OSError):
        full = e.errno in (errno.ENOSPC, errno.EDQUOT)
        super().__init__("out of disk space for temporary files" if full
                         else f"cannot write a temporary file ({e.strerror or type(e).__name__})")


class Decrypted(NamedTuple):
    length: Optional[int]       # without the padding; None if the padding is invalid
    raw: int                    # with the padding
    head: bytes                 # the first 16 bytes


def unwrap_key(kek: bytes, wrapped: bytes) -> bytes | None:
    """RFC 3394 AES key unwrap. None if the key is wrong (its integrity check fails)."""
    out = ctypes.create_string_buffer(max(len(wrapped), 1))
    n = c_size_t(len(wrapped))
    rc = _lib.CCSymmetricKeyUnwrap(_WRAP_AES, _IV_WRAP, len(_IV_WRAP), kek, len(kek), wrapped, len(wrapped),
                                   out, byref(n))
    return out.raw[:n.value] if rc == 0 and n.value else None


def decrypt_file(key: bytes, src: str, dst: str | None = None, tick=None) -> Decrypted:
    """AES-CBC decrypt src, into dst if given. tick(bytes) is called after every chunk.
    OSError: src can't be read. TempFileError: dst can't be written."""
    ref = c_void_p()
    rc = _lib.CCCryptorCreate(_DECRYPT, _AES, _CBC_NO_PADDING, key, len(key), b"\0" * _BLOCK, byref(ref))
    if rc != 0:
        raise CryptoError(f"CCCryptorCreate failed ({rc})")
    out = None
    try:
        buf, moved = ctypes.create_string_buffer(CHUNK + _BLOCK), c_size_t()
        view = memoryview(buf)
        size, raw, head, tail = 0, 0, b"", b""
        with open(src, "rb") as f:
            if dst:
                try:
                    out = open(dst, "wb", buffering=0)
                except OSError as e:
                    raise TempFileError(e) from None
            while chunk := f.read(CHUNK):
                rc = _lib.CCCryptorUpdate(ref, chunk, len(chunk), buf, len(buf), byref(moved))
                if rc != 0:
                    raise CryptoError(f"CCCryptorUpdate failed ({rc})")
                data = view[:moved.value]
                size += len(chunk)
                raw += len(data)
                if len(head) < _BLOCK:
                    head = (head + bytes(data[:_BLOCK]))[:_BLOCK]
                tail = (tail + bytes(data[-_BLOCK:]))[-_BLOCK:]
                if out:
                    _write(out, data)
                if tick:
                    tick(len(chunk))
        if size % _BLOCK:
            raise CryptoError("the size is not a multiple of 16")
    finally:
        _lib.CCCryptorRelease(ref)
        if out:
            out.close()
    pad = tail[-1] if tail else 0
    valid = 1 <= pad <= _BLOCK and tail.endswith(bytes([pad]) * pad)
    return Decrypted(raw - pad if valid else None, raw, head)


def _write(f, data) -> None:
    try:
        while len(data):
            data = data[f.write(data):]
    except OSError as e:
        raise TempFileError(e) from None
