"""Energy integration and run detection on the recorded bus (10-minute steady capture).

Bank: master 0 + slaves 2–6, one status frame per pack every ≈ 4.84 s, ~48 A discharge each,
SoC dropping ~2 pp. Timestamps are the capture's wall clock per received chunk.
"""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import pairwise
from statistics import fmean, median

import pytest

from jkbms2mqtt.capacity import SOC_DC_ESTIMATE_V1, RunDetector
from jkbms2mqtt.energy import Integrator, Sample
from jkbms2mqtt.protocol.jk_modbus import JkRealtime, decode_realtime
from jkbms2mqtt.protocol.jk_native import TYPE_STATUS, NativeFramer, status_registers
from tests.passive_replay import BANK_ADDRESSES, STEADY, load_chunks


def _status_by_pack() -> dict[int, list[tuple[float, JkRealtime]]]:
    framer = NativeFramer()
    out: dict[int, list[tuple[float, JkRealtime]]] = {a: [] for a in BANK_ADDRESSES}
    for t, chunk in load_chunks(STEADY):
        for f in framer.feed(chunk):
            if f.frame_type == TYPE_STATUS:
                out[f.address].append((t, decode_realtime(status_registers(f.data))))
    return out


@pytest.fixture(scope="module")
def frames() -> dict[int, list[tuple[float, JkRealtime]]]:
    return _status_by_pack()


@pytest.mark.parametrize("address", BANK_ADDRESSES)
def test_replay_integrates_every_pack_without_gaps(
    frames: dict[int, list[tuple[float, JkRealtime]]], address: int
) -> None:
    """CAP-01/02 on real data: T ≈ 4.84 s, max gap 3·T → no gaps, coverage 100 %, discharged
    Ah agrees with mean current × duration within 1 %; the SoC steps are not jumps."""
    rows = frames[address]
    cycle = median(b[0] - a[0] for a, b in pairwise(rows))
    assert cycle == pytest.approx(4.84, abs=0.05)
    max_gap = SOC_DC_ESTIMATE_V1.max_gap_s(cycle)

    integ = Integrator()
    nominal_ah = rows[0][1].nominal_capacity_ah
    det = RunDetector(nominal_ah=nominal_ah, nominal_kwh=nominal_ah * rows[0][1].cell_count * 3.2 / 1000)
    for t, live in rows:
        smp = Sample(datetime.fromtimestamp(t, UTC), t, live.total_voltage_v, live.total_current_a,
                     live.soc_percentage, 0)
        iv = integ.feed(smp, max_gap)
        assert det.feed(smp, iv, integ.totals, temp_c=max(live.probe_1_temp_c, live.probe_2_temp_c)) is None

    duration = rows[-1][0] - rows[0][0]
    tot = integ.totals
    assert 590 < duration < 600
    assert tot.gap_s == 0 and integ.ignored == 0
    assert tot.covered_s == pytest.approx(duration, abs=1e-3)       # coverage ≈ 100 %
    assert tot.charged_ah == 0 and tot.charged_kwh == 0             # the bank discharged throughout
    mean_current = -fmean(live.total_current_a for _, live in rows)
    assert tot.discharged_ah == pytest.approx(mean_current * duration / 3600, rel=0.01)
    mean_power = -fmean(live.total_voltage_v * live.total_current_a for _, live in rows)
    assert tot.discharged_kwh == pytest.approx(mean_power * duration / 3.6e6, rel=0.01)
    # BMS SoC moved by integer steps consistent with the integrated Ah: no jump flagged.
    soc_drop = rows[0][1].soc_percentage - rows[-1][1].soc_percentage
    assert 1 <= soc_drop <= 4
    assert abs(soc_drop - tot.discharged_ah / nominal_ah * 100) < 1.5
    assert det.soc_jumps == 0
