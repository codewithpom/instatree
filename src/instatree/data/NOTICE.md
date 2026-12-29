# names_in.tsv.gz

Female and male record counts per first name in the Indian electoral rolls, as
aggregated by naampy (v2_1k global binary lookup, names with at least 1,000 records).

- Source: Chintalapati, Laohaprapanon and Sood, naampy, Harvard Dataverse,
  doi:10.7910/DVN/WZGJBM (dataset version 3.2)
- Licence: CC0 1.0 (public domain dedication)
- File used: `naampy_v2_1k_global_binary.parquet` from huggingface.co/gojiberries/naampy,
  revision 72d5ec16d3ede38e3627504a108b69ffd114c813,
  sha256 bbf67a2d468eac870bc9264704db6afb4ccfb6c4b28c6a1ca60c274038f11cc9
- Converted to tab-separated `name, female, male` and gzipped; no rows changed.

The counts describe names across many people. They say nothing about any one
person's gender, and third-gender records are not included in the source table.
