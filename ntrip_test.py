import base64
import socket
import time
import getpass

HOST = "caster.in-staging-all-freq-01.ce.swiftnav.com"
PORT = 2101
MOUNTPOINT = "NXRTK MSM5"
USERNAME = "airtel.staging.demo"

password = getpass.getpass("NTRIP password: ")

auth = base64.b64encode(
    f"{USERNAME}:{password}".encode()
).decode()

request = (
    f"GET /{MOUNTPOINT} HTTP/1.0\r\n"
    f"Host: {HOST}:{PORT}\r\n"
    f"User-Agent: NTRIP RTCM-Dashboard/1.0\r\n"
    f"Authorization: Basic {auth}\r\n"
    f"Ntrip-Version: Ntrip/1.0\r\n"
    f"Connection: close\r\n"
    f"\r\n"
).encode()

print("\nConnecting to NTRIP caster...")

sock = socket.create_connection((HOST, PORT), timeout=15)
sock.sendall(request)

print("Connected. Waiting for NTRIP response...\n")

sock.settimeout(5)

data = b""

try:
    while len(data) < 4096:
        chunk = sock.recv(4096)

        if not chunk:
            break

        data += chunk

        if len(data) >= 4096:
            break

except socket.timeout:
    pass

print("Received:", len(data), "bytes")
print("\nFirst response bytes:")
print(data[:500])

print("\nHex preview:")
print(data[:64].hex(" "))

sock.close()
