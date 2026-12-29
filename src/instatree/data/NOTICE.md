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

# names_world.bin.gz

The share of female records for 2,126,127 given names from WIPO's World Gender-Name
Dictionary 2.0 (WGND 2.0), which pools national name statistics and name lists from
195 countries and territories, India included.

- Source: Raffo, J. (2021). WGND 2.0. World Intellectual Property Organization;
  github.com/IES-platform/r4r_gender, Harvard Dataverse (WGND collection)
- Licence: Creative Commons Attribution 3.0 IGO (CC BY 3.0 IGO). Attribution: "Data from
  the World Gender-Name Dictionary 2.0, World Intellectual Property Organization (WIPO)."
- Copy used: the per-name gender shares bundled in the `global-gender-predictor` 0.0.5
  wheel on PyPI (MIT, attract.ai), sha256
  68bc56cc3b529c34d454833ed59d7f5c7f499cffc3932e4f48779833d0de435f, because WIPO's own
  download link no longer works
- Changes: kept single-word names of 2 to 12 letters a-z; left out names the sources give
  no gender for ("?"); female share = F / (F + M), stored as one byte (x250) after the
  name padded to 12 bytes, records sorted so they can be searched by halves.
  sha256 of the file: 5ae421334cc052c5c3ccaae1f30cb073e59bf33a6bc45328ef3497865073e783

# names_lists.tsv.gz

43,045 words labelled "f" (woman's name), "m" (man's name) or "-" (an ordinary word or place).

- Source: shisha-07, Indian Names & Gender Dataset, Apache License 2.0,
  huggingface.co/datasets/shisha-07/Indian_Names_with_Gender_Dataset,
  revision 987b6a5e0b528cb5b7e568f3f59414c5e923f495, sha256 of the CSV
  aaa2307669060aadd180ba016775952158e7402850df4cacddcb8682289780c5
- Source: Faruk Ahmad, Bengali Female VS Male Names, Academic Free License 3.0,
  huggingface.co/datasets/faruk/bengali-names-vs-gender,
  revision ca5782a21d5111b3c8a8d0046c70c5e490bb3b02, sha256 of the CSV
  208c5cb6cb1ba86127326835be0530f035881c3c1b40a989850b76ece7938d4b
- Changes: names spelt in lowercase Latin letters, first names only, words under 3 letters
  and words with more than one label left out, labels renamed, both lists merged and gzipped.
  sha256 of the file: d6b6ea8b48251f58d9690b319ad230f3a97e2368cae70a3dffc92adde4fb95e9

The shares in both tables describe names across many people. They say nothing about any one
person's gender, and third-gender records are not included in either source.
