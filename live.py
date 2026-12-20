"""Send a video to a deck while it is still being converted.

VirtualDJ reads the whole file with one request and shows how much of it has arrived: "Downloading 40%".
So the file starts with an empty box, which players skip, and its bytes are sent as the conversion goes on.
The real video follows. Its size is not known at the start, so another empty box fills the space left over.
"""
import struct
import time

FTYP = struct.pack(">I4s4sI", 32, b"ftyp", b"isom", 512) + b"isomiso2avc1mp41"
BYTES_PER_SECOND = 100_000           # room for the real video: those tried took 53,000 to 80,000
MARGIN = 1_000_000
MAX_FILLER = 250_000_000             # enough for 90% of a song of 4 minutes; longer ones jump from a lower percentage
CHUNK = 256 * 1024


def sizes(duration):
    """Return (size of the empty box, size of the whole file) for a song of this length."""
    room = int(duration * BYTES_PER_SECOND) + MARGIN
    filler = max(room, min(9 * room, MAX_FILLER))      # the percentage jumps to 100 once only the room is left
    return filler, len(FTYP) + filler + room


def _boxes(data, start, end):
    while start + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, start)
        if size == 1:
            size = struct.unpack_from(">Q", data, start + 8)[0]
        size = size or end - start
        if size < 8 or start + size > end:
            raise ValueError("not a valid MP4 file")
        yield kind, start, start + size
        start += size


def _move(data, start, end, distance):
    """The index of an MP4 holds positions in the file: correct them for a video that starts further on."""
    for kind, a, b in _boxes(data, start, end):
        if kind in (b"moov", b"trak", b"mdia", b"minf", b"stbl"):
            _move(data, a + 8, b, distance)
        elif kind in (b"stco", b"co64"):
            entry = ">I" if kind == b"stco" else ">Q"
            for i in range(struct.unpack_from(">I", data, a + 12)[0]):
                o = a + 16 + i * struct.calcsize(entry)
                struct.pack_into(entry, data, o, struct.unpack_from(entry, data, o)[0] + distance)


def send(write, duration, progress, video):
    """Write the whole file. progress() returns 0 to 1, or None once the video is ready; it raises if there will be none."""
    filler, total = sizes(duration)
    write(FTYP + struct.pack(">I4s", filler, b"free"))
    sent = 8
    while sent < filler:
        done = progress()
        # Always a little more, so that the player does not give up while the song waits for its turn.
        target = filler if done is None else min(filler - 1, max(sent + 64, int(filler * done)))
        while sent < target:
            block = min(CHUNK, target - sent)
            write(bytes(block))
            sent += block
        if done is not None:
            time.sleep(0.25)

    data = bytearray(video.read_bytes())
    kind, _, start = next(_boxes(data, 0, len(data)))
    if kind != b"ftyp":
        raise ValueError("not a valid MP4 file")
    left = total - len(FTYP) - filler - (len(data) - start)
    if left < 8:
        raise ValueError("the video is larger than expected; load the song again")
    _move(data, start, len(data), len(FTYP) + filler - start)
    write(memoryview(data)[start:])
    write(struct.pack(">I4s", left, b"free"))
    left -= 8
    while left:
        block = min(CHUNK, left)
        write(bytes(block))
        left -= block
