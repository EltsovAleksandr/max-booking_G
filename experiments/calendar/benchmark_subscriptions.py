"""Reproducible benchmark: authorized feed render + SHA-256, not DB or HTTP.

Run python -m experiments.calendar.benchmark_subscriptions from repo root.
"""
from statistics import median
from time import perf_counter
from icalendar import Calendar

from .subscription_test_support import FULL, booking, fixture


def main() -> None:
    for count in (1, 100, 1000, 10000):
        repo, _, manager, feed = fixture()
        for i in range(1, count+1):
            booking(repo, booking_id=i)
        issued = manager.create(1, name="Benchmark", settings=FULL, request_id="bench")
        assert issued.link is not None
        times = []
        for _ in range(3):
            start = perf_counter()
            response = feed.get(issued.link.token)
            times.append((perf_counter()-start)*1000)
            assert response.status == 200
        # Independently parse the last output outside the timed interval.
        events = Calendar.from_ical(response.body).walk("VEVENT")
        assert len(events) == count
        assert len({str(e["UID"]) for e in events}) == count
        assert len(response.body) > 0
        assert feed.get(issued.link.token, if_none_match=dict(response.headers)["ETag"]).status == 304
        print(f"{count:5d} | {len(response.body):8d} bytes | "
              f"{median(times):9.3f} ms median | samples "
              + ", ".join(f"{t:.3f}" for t in times))


if __name__ == "__main__":
    main()
