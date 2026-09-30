from pathlib import Path
from collections import Counter
from pyrtcm import RTCMReader


BASE_DIR = Path(__file__).resolve().parent
RTCM_FILE = BASE_DIR / "recordings" / "rtcm_test_2026-09-22.bin"


print("========================================")
print("       RTCM FILE ANALYSIS")
print("========================================")
print(f"File: {RTCM_FILE}")
print()


message_counts = Counter()
total_messages = 0
total_bytes = 0


with open(RTCM_FILE, "rb") as stream:

    reader = RTCMReader(stream)

    for raw_data, parsed_data in reader:

        total_messages += 1
        total_bytes += len(raw_data)

        message_type = parsed_data.identity

        message_counts[message_type] += 1


print("========================================")
print("       ANALYSIS SUMMARY")
print("========================================")

print(f"Total RTCM messages: {total_messages}")
print(f"Total RTCM data: {total_bytes} bytes")

print()
print("Message counts:")
print("----------------------------------------")

for message_type, count in sorted(message_counts.items()):
    print(f"RTCM {message_type}: {count}")


print()
print("========================================")
print("       ANALYSIS FINISHED")
print("========================================")