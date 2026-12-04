"""SITL return proof via the real position dispatcher, without a socket."""
from types import SimpleNamespace

import pytest

from uav_runtime.adapters import mavlink_backend_session as transport
from uav_runtime.adapters.mavlink_backend_config import MavlinkBackendConfig


@pytest.fixture
def rx(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(transport, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    ))
    session = transport.MavlinkBackendSession.from_config(MavlinkBackendConfig(
        backend_mode="sitl", transport_endpoint="udpin:127.0.0.1:14540",
        target_system=1, target_component=1,
    ))

    def sample(at, speed):
        clock[0] = at
        axes = dict(zip(("vx", "vy", "vz"), speed)) if speed is not None else {}
        session.dispatch_message(SimpleNamespace(
            get_type=lambda: "LOCAL_POSITION_NED", get_srcSystem=lambda: 1, get_srcComponent=lambda: 1,
            time_boot_ms=int(at * 1000), x=0.2, y=0.0, z=-10.0, **axes,
        ))

    def observe_return():
        return session.observe_arrival(
            north_m=0.0, east_m=0.0, down_m=-10.0, tolerance_m=0.3, hold_s=2.0,
            max_horizontal_mps=0.15, max_vertical_mps=0.10, timeout_s=0.2, after_sequence=0,
        )

    return SimpleNamespace(session=session, sample=sample, observe_return=observe_return)


def test_position_inside_return_tolerance_while_moving_does_not_settle(rx):
    for i in range(10):
        rx.sample(100 + i * 0.25, (0.30, 0.0, 0.05))

    proof = rx.observe_return()
    assert proof["observed"] is False and proof["settled"] is False
    assert proof["reason"] == "arrival_timeout"
    assert proof["last_error_m"] == pytest.approx(0.2)
    assert proof["speed_mps"] == {"horizontal": 0.30, "vertical": 0.05}


def test_same_frame_position_and_speed_settle_after_two_seconds_of_fresh_samples(rx):
    for i in range(9):
        rx.sample(100 + i * 0.25, (0.06, -0.08, -0.05))

    proof = rx.observe_return()
    pose = rx.session.local_position_evidence()
    assert proof["observed"] is True and proof["settled"] is True and proof["hold_s"] == 2.0
    assert proof["max_speed_mps"] == {"horizontal": 0.15, "vertical": 0.10}
    assert proof["speed_mps"] == {"horizontal": 0.1, "vertical": 0.05}
    assert proof["position_sample"]["sequence"] == pose["position_sequence"] == 9
    assert proof["position_sample"]["sample_timestamp"] == pose["sample_timestamp"]
    assert proof["position_sample"]["velocity_ned_mps"] == pose["velocity_ned_mps"] == (0.06, -0.08, -0.05)


@pytest.mark.parametrize("break_in_hold", [None, (0.0, 0.0, float("nan")), (0.0, 0.0, -0.11), "gap"])
def test_missing_invalid_or_fast_vertical_speed_or_gap_interrupts_hold(rx, break_in_hold):
    for i in range(4):
        rx.sample(100 + i * 0.25, (0.0, 0.0, 0.0))
    if break_in_hold != "gap":
        rx.sample(101, break_in_hold)
        if break_in_hold is None or break_in_hold[2] != break_in_hold[2]:
            assert rx.session.local_position_evidence()["velocity_ned_mps"] is None
    for i in range(5):
        rx.sample(101.5 + i * 0.25, (0.0, 0.0, 0.0))

    proof = rx.observe_return()
    assert proof["observed"] is False and proof["settled"] is False


def test_polling_one_cached_pose_does_not_count_as_two_seconds(rx):
    rx.sample(100.0, (0.0, 0.0, 0.0))
    proof = rx.session.observe_arrival(
        north_m=0.0, east_m=0.0, down_m=-10.0, tolerance_m=0.3, hold_s=2.0,
        max_horizontal_mps=0.15, max_vertical_mps=0.10, timeout_s=3.0, after_sequence=0,
    )
    assert proof["observed"] is False and proof["samples"] == 1
