# test_bootstrap: project-level bootstrap smoke (a placeholder).

"""The main package's full boot ends in a headless **main loop**: ``_boot()`` is
followed by ``app.exec()``, which blocks in ``HeadlessMainLoop.run()`` until
SIGINT/SIGTERM. So this level keeps a placeholder rather than starting it.

What is worth testing at the project level — the ``configue.bootstrap`` container
wiring that ``main.py`` calls — lives in
``tests/test_configue/test_container_bootstrap.py``, next to the declarations it
wraps; the configurator's own facade smoke lives in
``tests/test_configue/test_bootstrap.py``.

When the application grows a bounded boot (a "run one round then exit" mode), its
end-to-end case goes here.
"""

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


@pytest.mark.skip(
    reason="main() enters the headless main loop; the config wiring smoke lives in "
           "tests/test_configue/test_container_bootstrap.py",
)
def test_project_bootstrap():
    """The main package's end-to-end boot goes here once it can stop itself."""
    from albuswall import main  # noqa: F401
    # main()
