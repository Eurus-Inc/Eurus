"""One parser per document type. Each turns bytes into a ParseResult (edm.py) and raises PermanentFailure for files
that can never be indexed. They run only inside the parse child (child.py)."""
