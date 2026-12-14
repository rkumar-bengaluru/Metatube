`metatube.yaml` is `store export` of `tests/store_seed.py`'s `seed_v1` (series `sub/ser`, channel `UCa`) made by the
pre-change code, MetaTube 0.7.1's store at commit f733040 (a detached worktree of it), with `make_golden.py`;
`test_export_bytes_unchanged_by_the_cutover` compares the post-cutover export with it byte for byte.
