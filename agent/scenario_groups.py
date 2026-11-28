"""Tier A: reuse a context-managed environment with consumer-owned case isolation.

No Compose, ports or product state belongs here. A failed case or reset retires
the environment, so the next case cannot inherit a partially cleaned fixture.
"""
from __future__ import annotations

from contextlib import contextmanager
import time


class ScenarioGroup:
    def __init__(self, create, begin, finish):
        self.create = create
        self.begin = begin
        self.finish = finish
        self.environment = None
        self.context = None
        self.starts = 0
        self.reuses = 0
        self.retirements = 0
        self.poisoned = False
        self.cases = []

    @contextmanager
    def case(self, case_id):
        started = time.monotonic()
        fresh = self.environment is None
        failed = True
        try:
            if self.poisoned:
                self.close()
                fresh = True
            if fresh:
                environment = self.create(case_id)
                context = environment.__enter__()
                self.environment, self.context = environment, context
                self.starts += 1
            else:
                self.reuses += 1
            self.begin(self.context, case_id, fresh)
            case_error = None
            try:
                yield self.context
                failed = False
            except BaseException as error:
                case_error = error
                raise
            finally:
                try:
                    self.finish(self.context, case_id, failed)
                except Exception as finish_error:
                    if case_error is None:
                        raise
                    case_error.add_note(f"Case evidence capture also failed: {finish_error}")
        except BaseException as error:
            failed = True
            # Cleanup must not hide the original case/reset exception.
            try:
                self.close()
            except Exception as cleanup_error:
                self.poisoned = True
                error.add_note(f"Group cleanup also failed: {cleanup_error}")
            raise
        finally:
            self.cases.append({"case": case_id, "fresh_stack": fresh,
                               "failed": failed, "duration_seconds": time.monotonic() - started})

    def close(self):
        if self.environment is not None:
            environment = self.environment
            self.poisoned = True
            environment.__exit__(None, None, None)
            self.environment, self.context = None, None
            self.poisoned = False
            self.retirements += 1

    def report(self):
        return {"starts": self.starts, "reuses": self.reuses, "retirements": self.retirements,
                "cases": list(self.cases)}
