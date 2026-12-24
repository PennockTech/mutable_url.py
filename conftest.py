import sys

if sys.version_info >= (3, 11):
    from sybil import Sybil
    from sybil.document import PythonDocStringDocument
    from sybil.parsers.markdown import PythonCodeBlockParser, SkipParser
    from sybil.parsers.rest import DocTestParser
    from sybil.parsers.rest import PythonCodeBlockParser as RestCodeBlockParser

    readme = Sybil(
        parsers=[PythonCodeBlockParser(), SkipParser()],
        patterns=['README.md'],
    )
    docstrings = Sybil(
        parsers=[RestCodeBlockParser(), DocTestParser()],
        patterns=['src/mutable_url/*.py'],
        document_types={'.py': PythonDocStringDocument},
    )
    pytest_collect_file = (readme + docstrings).pytest()
