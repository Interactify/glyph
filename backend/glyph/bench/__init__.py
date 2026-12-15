"""A benchmark runner: one command boots scratch Glyph instances from the code under test, runs a
benchmark prompt on fresh clones n times, collects the answers from each scratch database and writes
a sheet that can be scored blind.

    python -m glyph.bench run <bench.toml> --condition NAME=<code> … --out DIR
    python -m glyph.bench sheet DIR
    python -m glyph.bench unblind DIR --scores DIR/scores.csv

Nothing here names a project: a benchmark is a data file, and a run needs only the command line.
No API key is ever copied, read or written — keys reach a scratch instance only through
`GLYPH_API_KEYS` in its environment.
"""
