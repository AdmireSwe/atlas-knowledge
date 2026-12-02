# Parser specimens

These original, fictional workshop records and their expected results are distributed under the [project licence](../../../LICENSE). The source contains no personal data. The PDF was typeset with ReportLab's built-in Helvetica in invariant mode. The DOCX contains a small, hand-authored WordprocessingML document, package relationships and core properties. Neither file needs an external resource. The other specimens are hand-authored UTF-8 text except for the deliberately invalid byte in the decoding case.

The manifest pins each specimen's exact SHA-256 digest and media type. For valid inputs it gives ordered section text, zero-based ordinals, available one-based page numbers and required parser metadata. Implementations may attach additional validated metadata. The PDF has two physical pages. The DOCX has two paragraphs without established page numbers. The JSON examples cover object and array roots, including RFC 6901 escaping for slash and tilde in a key. Expected passages and metadata were transcribed from the source documents independently of the ATLAS parser.

The invalid inputs distinguish unsupported media, incomplete or malformed files, and valid documents without extractable text. The whitespace-only TXT contains an em space and newline. See the [M1 acceptance criteria](../../../specs/acceptance-criteria.md#m1--ingestion-and-persistent-indexing).
