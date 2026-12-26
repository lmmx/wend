"""The tutorial's sessions give the output they show."""

import doctest
import re
from pathlib import Path


def test_tutorial():
    text = re.sub(r"^```.*$", "", Path(__file__).with_name("TUTORIAL.md").read_text(), flags=re.M)
    session = doctest.DocTestParser().get_doctest(text, {}, "TUTORIAL.md", "TUTORIAL.md", 0)
    flags = doctest.ELLIPSIS | doctest.IGNORE_EXCEPTION_DETAIL
    result = doctest.DocTestRunner(optionflags=flags).run(session)
    assert result.attempted > 8 and result.failed == 0
