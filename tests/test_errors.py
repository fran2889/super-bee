from coder_bee.errors import CoderBeeError, InputError, RunFailure


def test_input_error_is_a_coder_bee_error():
    assert issubclass(InputError, CoderBeeError)


def test_run_failure_carries_stage_and_detail():
    exc = RunFailure("execute", "boom")
    assert isinstance(exc, CoderBeeError)
    assert exc.stage == "execute"
    assert exc.detail == "boom"
    assert "execute" in str(exc)
    assert "boom" in str(exc)
