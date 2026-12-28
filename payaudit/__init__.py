"""payaudit — invoice audit, dispute workflow and operations tooling.

Builds on the v1 reporting pipeline (src/): the same sources and validation checks feed a
rules engine that audits every invoice line, raises disputes, routes them to owner queues
and tracks them through an SLA-bound lifecycle.  Run `python -m payaudit --help`.
"""
__version__ = "2.0.0"
