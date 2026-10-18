# Benchmarks

Command: `PYTHONPATH=src python benchmarks/bench_chunked.py 200000`

Measured in the development sandbox (200,000 rows, 14.4 MB CSV, completeness + uniqueness +
validity checks, `tracemalloc` enabled, which slows execution several-fold):

| Strategy | Time | Peak traced memory | Rows/s (with tracemalloc) |
|---|---|---|---|
| Streaming (chunked) | 24.3 s | 26.4 MB | 8,225 |
| Materialise all rows first | 23.0 s | 158.3 MB | 8,713 |

Takeaways: streaming uses about one sixth of the memory for the same work and the same
speed within noise. Absolute throughput here is pessimistic because of tracemalloc overhead;
re-run on your hardware for real numbers. Peak memory for streaming is dominated by the
uniqueness key set.
