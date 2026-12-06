from biddesk import evals


def test_offline_eval_gates_pass():
    assert evals.main.__module__  # import works
    import sys
    sys.argv = ["evals"]
    assert evals.main() == 0
