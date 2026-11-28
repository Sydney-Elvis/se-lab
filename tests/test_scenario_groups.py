from contextlib import contextmanager

import pytest

from agent.scenario_groups import ScenarioGroup


def make_group(events, begin=None, finish=None):
    @contextmanager
    def create(case):
        events.append(("start", case))
        try:
            yield object()
        finally:
            events.append(("stop", case))
    return ScenarioGroup(create, begin or (lambda *a: None), finish or (lambda *a: None))


def test_cases_share_one_environment_and_close_once():
    events = []
    group = make_group(events)
    for case in ("B", "A", "B"):
        with group.case(case) as context:
            if case == "B" and not group.cases:
                original = context
            assert context is original
    group.close()
    group.close()
    assert events == [("start", "B"), ("stop", "B")]
    assert group.report()["starts"] == 1 and group.reuses == 2


@pytest.mark.parametrize("failure", ["begin", "body", "finish"])
def test_failure_retires_group_and_next_case_gets_new_environment(failure):
    events = []
    def callback(stage):
        def run(context, case, *_):
            if case == "bad" and failure == stage:
                raise ValueError(stage)
        return run
    group = make_group(events, callback("begin"), callback("finish"))
    with pytest.raises(ValueError):
        with group.case("bad"):
            if failure == "body":
                raise ValueError("body")
    with group.case("good"):
        pass
    group.close()
    assert [e[0] for e in events] == ["start", "stop", "start", "stop"]
    assert group.starts == 2 and group.retirements == 2


def test_evidence_failure_does_not_hide_the_case_error():
    def finish(*_):
        raise RuntimeError("evidence failed")
    group = make_group([], finish=finish)
    with pytest.raises(ValueError, match="original") as error:
        with group.case("bad"):
            raise ValueError("original")
    assert "evidence failed" in str(error.value.__notes__)


def test_a_failed_retirement_must_be_retried_before_starting_another_environment():
    calls = []
    class Environment:
        def __enter__(self):
            calls.append("start")
            return self
        def __exit__(self, *_):
            calls.append("stop")
            if calls.count("stop") == 1:
                raise RuntimeError("stop failed")
    group = ScenarioGroup(lambda _: Environment(), lambda *a: None, lambda *a: None)
    with pytest.raises(ValueError):
        with group.case("bad"):
            raise ValueError("case failed")
    assert group.poisoned
    with group.case("good"):
        pass
    group.close()
    assert calls == ["start", "stop", "stop", "start", "stop"]
