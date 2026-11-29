# Fixtures (synthetic, CC0 1.0)

- two_row_chain.jsonl - a valid wr-0.1 two-record chain over synthetic
  artifacts. All digests are real sha256-file digests computed by
  wr_format.py over the synthetic artifact bytes named in each record.
- two_row_chain_edited.jsonl - the same chain with the first record's
  timestamp edited. The v0.1 chain still validates and the head is
  unchanged (the disclosed defect); the checkpoint catches it.
- checkpoint.json - make_checkpoint() output over two_row_chain.jsonl at
  seq 2, holder SZL, chain_id wink-fixtures.

No measured values. No counterparty records. Safe to publish.
