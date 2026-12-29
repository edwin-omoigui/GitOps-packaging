from pipeline import demo
from pipeline.__main__ import execute


def test_the_demo_runs(repo):
    """The demo fails by itself when a refusal does not happen."""
    demo.run(repo.root, execute)
