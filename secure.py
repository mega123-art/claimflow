# Encryption for saved claims (AES-GCM, from the "cryptography" library).

import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer


class Cipher:
    """LangGraph calls encrypt() before saving and decrypt() after loading."""

    def __init__(self, key):
        self.aes = AESGCM(key.encode())

    def encrypt(self, data):
        nonce = os.urandom(12)  # a new random number every time
        return "aesgcm", nonce + self.aes.encrypt(nonce, data, None)

    def decrypt(self, name, data):
        if name != "aesgcm":
            raise ValueError("Unknown encryption: " + name)
        return self.aes.decrypt(data[:12], data[12:], None)


def encrypted_serializer():
    return EncryptedSerializer(Cipher(os.environ["LANGGRAPH_AES_KEY"]))
