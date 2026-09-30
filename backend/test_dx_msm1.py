import os
import socket
import base64
import time
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

host = os.getenv("NTRIP_HOST")
port = int(os.getenv("NTRIP_PORT"))
username = os.getenv("NTRIP_USERNAME")
password = os.getenv("NTRIP_PASSWORD")

mountpoint = "DX-MSM1"

auth = base64.b64encode(
    f"{username}:{password}".encode()
).decode()

request = (
    f"GET /{mountpoint} HTTP/1.0\r\n"
    f"Host: {host}:{port}\r\n"
    f"User-Agent: RTCM-Dashboard/1.0\r\n"
    f"Authorization: Basic {auth}\r\n"
    f"Ntrip-Version: Ntrip/1.0\r\n"
    f"\r\n"
).encode()

print("Connecting to MSM5 mountpoint...")

sock = socket.create_connection((host, port), timeout=15)
sock.settimeout(5)
sock.sendall(request)

first = sock.recv(4096)

print()
print("First response:")
print(first[:100].decode("latin1", errors="replace"))

if b"200 OK" not in first:
    print()
    print("MSM5 connection was NOT accepted.")
    sock.close()
    raise SystemExit(1)

if b"\r\n\r\n" in first:
    header_end = first.find(b"\r\n\r\n")
    data = bytearray(first[header_end + 4:])
else:
    header_end = first.find(b"\r\n")
    data = bytearray(first[header_end + 2:])

print()
print("MSM5 connection accepted.")
print("Receiving for 20 seconds...")

start = time.time()

while time.time() - start < 30:
    try:
        chunk = sock.recv(8192)

        if not chunk:
            print("Stream closed by caster.")
            break

        data.extend(chunk)

    except socket.timeout:
        continue

sock.close()

output = Path("backend/recordings/dx_msm1_test.bin")
output.write_bytes(data)

print()
print("Test finished.")
print("Bytes received:", len(data))
print("Saved to:", output)

if len(data) > 0:
    print("DATA IS ARRIVING.")
else:
    print("NO DATA RECEIVED.")
