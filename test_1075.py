from pathlib import Path
import io
from pyrtcm import RTCMReader

file_path = Path("backend/recordings/rtcm_test_2026-09-22.bin")
data = file_path.read_bytes()

print("File size:", len(data))

position = 0

while position < len(data):
    i = data.find(b"\xd3", position)

    if i == -1:
        break

    if i + 3 > len(data):
        break

    length = ((data[i + 1] & 0x03) << 8) | data[i + 2]
    frame_end = i + length + 6

    if frame_end > len(data):
        break

    frame = data[i:frame_end]

    try:
        reader = RTCMReader(
            io.BytesIO(frame),
            validate=1,
            quitonerror=1,
            labelmsm=1,
            parsed=1
        )

        raw, msg = next(iter(reader))

        if msg is not None and getattr(msg, "DF002", None) == 1075:
            print("\n==============================")
            print("1075 FOUND")
            print("==============================")

            print("TYPE:", type(msg))
            print("IDENTITY:", msg.identity)
            print("IS MSM:", msg.ismsm)

            names = [
                name for name in dir(msg)
                if not name.startswith("_")
            ]

            print("\nPUBLIC ATTRIBUTES:")
            print(names)

            print("\nNUMBER OF ATTRIBUTES:", len(names))

            print("\nIMPORTANT VALUES:")

            for name in names:
                if name in ["identity", "ismsm", "payload", "serialize"]:
                    continue

                try:
                    value = getattr(msg, name)

                    if not callable(value):
                        print(name, "=", value)

                except Exception as e:
                    print(name, "= ERROR:", e)

            break

    except Exception as e:
        pass

    position = frame_end

print("\nTEST FINISHED")


