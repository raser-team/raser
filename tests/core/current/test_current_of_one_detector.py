from raser.core.current.cal_current import deposits_in
from raser.core.deposit.deposits import EventDeposits


def test_the_deposits_of_one_detector_keep_their_own_pairs():
    record = EventDeposits(
        event=7,
        detector=["I_-1_0", "I_0_0", "I_-1_0", "I_0_0", "I_0_0"],
        x=[1.0, 2.0, 3.0, 4.0, 5.0],
        y=[10.0, 20.0, 30.0, 40.0, 50.0],
        z=[100.0, 200.0, 300.0, 400.0, 500.0],
        t=[0.1, 0.2, 0.3, 0.4, 0.5],
        e=[1e-3, 2e-3, 3e-3, 4e-3, 5e-3],
        pairs=[11.0, 22.0, 33.0, 44.0, 55.0],
    )
    one = deposits_in(record, "I_-1_0")
    assert one.event == 7
    assert one.detector == ["I_-1_0", "I_-1_0"]
    assert (one.x, one.y, one.z, one.t, one.e) == (
        [1.0, 3.0],
        [10.0, 30.0],
        [100.0, 300.0],
        [0.1, 0.3],
        [1e-3, 3e-3],
    )
    assert sum(one.pairs) == 44.0
    assert sum(deposits_in(record, "I_0_0").pairs) == 121.0
    assert deposits_in(record, "II_0_0").detector == []


def test_the_deposits_of_one_detector_keep_their_optional_columns():
    record = EventDeposits(
        event=7,
        detector=["I_-1_0", "I_0_0", "I_-1_0", "I_0_0"],
        x=[1.0, 2.0, 3.0, 4.0],
        y=[10.0, 20.0, 30.0, 40.0],
        z=[100.0, 200.0, 300.0, 400.0],
        t=[0.1, 0.2, 0.3, 0.4],
        e=[1e-3, 2e-3, 3e-3, 4e-3],
        pairs=[11.0, 22.0, 33.0, 44.0],
        x_start=[0.1, 0.2, 0.3, 0.4],
        y_start=[10.1, 20.2, 30.3, 40.4],
        z_start=[99.0, 199.0, 299.0, 399.0],
        t_fwhm=[1e-12, 2e-12, 3e-12, 4e-12],
        track_id=[1, 2, 3, 4],
        parent_id=[0, 1, 0, 3],
        pdg=[11, -13, 11, -13],
    )

    one = deposits_in(record, "I_-1_0")

    assert one.pairs == [11.0, 33.0]
    assert (one.x_start, one.y_start, one.z_start) == ([0.1, 0.3], [10.1, 30.3], [99.0, 299.0])
    assert one.t_fwhm == [1e-12, 3e-12]
    assert (one.track_id, one.parent_id, one.pdg) == ([1, 3], [0, 0], [11, 11])
    absent = deposits_in(EventDeposits(1, ["I_0_0"], [1.0], [2.0], [3.0], [0.1], [1e-3]), "I_0_0")
    assert (absent.x_start, absent.t_fwhm, absent.track_id) == (None, None, None)
