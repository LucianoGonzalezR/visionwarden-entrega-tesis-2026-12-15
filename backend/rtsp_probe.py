"""Isolated bounded OpenCV probe. Input is private stdin, never command args."""
import json
import sys
import time


def probe(url, opener):
    begin = time.monotonic()
    cap = None
    result = dict(connected=False, video_available=False, width=None, height=None,
                  latency_ms=None, error_code="CONNECTION_FAILED")
    try:
        cap = opener(url)
        if not cap.isOpened():
            return result
        ok, frame = cap.read()
        if not ok or frame is None or not frame.size:
            result["error_code"] = "NO_VIDEO_FRAME"
            return result
        result.update(connected=True, video_available=True, width=int(frame.shape[1]),
                      height=int(frame.shape[0]), latency_ms=int((time.monotonic()-begin)*1000),
                      error_code=None)
    except Exception:
        result["error_code"] = "RTSP_ERROR"
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
    return result


if __name__ == "__main__":
    from .capture import open_rtsp
    url = json.loads(sys.stdin.read())
    print(json.dumps(probe(url, lambda value: open_rtsp(value, bounded=True))))
