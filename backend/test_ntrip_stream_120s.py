import os
import socket
import base64
import time

from dotenv import load_dotenv

load_dotenv()

host = os.getenv("NTRIP_HOST")
port = int(os.getenv("NTRIP_PORT"))
mountpoint = os.getenv("NTRIP_MOUNTPOINT")
username = os.getenv("NTRIP_USERNAME")
password = os.getenv("NTRIP_PASSWORD")

auth = base64.b64encode(
    f"{username}:{password}".encode()
).decode()

request = (
    f"GET /{mountpoint} HTTP/1.0\r\n"
    f"Host: {host}:{port}\r\n"
    f"User-Agent: NTRIP RTCM-Dashboard/1.0\r\n"
    f"Authorization: Basic {auth}\r\n"
    f"Ntrip-Version: Ntrip/1.0\r\n"
    f"\r\n"
).encode()

print("Connecting to NTRIP caster...")

sock = socket.create_connection(
    (host, port),
    timeout=15
)

sock.settimeout(5)

sock.sendall(request)

first = sock.recv(4096)

print()
print("First response received:")
print(first[:200].decode("latin1", errors="replace"))

if b"200 OK" not in first:
    print()
    print("NTRIP connection was NOT accepted.")
    sock.close()
    raise SystemExit(1)

print()
print("NTRIP connection accepted.")
print("Receiving data for 10 seconds...")

data = bytearray()

# Anything after the response header is already RTCM data.
header_end = first.find(b"\r\n\r\n")

if header_end != -1:
    data.extend(first[header_end + 4:])

start = time.time()

while time.time() - start < 120:

    try:
        chunk = sock.recv(8192)

        if not chunk:
            print("Stream closed by caster.")
            break

        data.extend(chunk)

    except socket.timeout:
        continue

sock.close()

output = "backend/recordings/live_test.bin"

with open(output, "wb") as f:
    f.write(data)

print()
print("Test finished.")
print("RTCM bytes received:", len(data))
print("Saved to:", output)

if len(data) > 0:
    print("RTCM DATA IS ARRIVING.")
else:
    print("NO RTCM DATA RECEIVED.")
