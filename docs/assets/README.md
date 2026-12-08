# remmi's logo

| File | What it's for |
|---|---|
| `remmi-logo-light.svg`, `remmi-logo-dark.svg` | The logo, for light and dark backgrounds. The masters: edit these. |
| `remmi-logo-mono.svg` | The logo in one color (SIFT dark), for backgrounds neither full-color version suits, such as a mid gray. |
| `remmi-logo-light.png`, `remmi-logo-dark.png` | The README's header, rendered from the SVGs at 1280 px wide. |
| `remmi-mark.svg`, `remmi-mark.png` | The square mark on a white tile, for avatars and favicons (the PNG is 512 px). |
| `remmi-social-preview.png` | A 1280×640 social preview card, uploaded in the repository's settings (Settings → General → Social preview); it isn't shown from here. |

The design, "Chorus": three talkers of different sizes, in SIFT purple
(`#a000aa`), teal (`#46a0a0`), and light purple (`#c864d7`), are the
services remmi speaks to. Each says its piece in a dotted line, and the
lines curve into one common stream, carrying all their colors: many
sources, one shape of answer. The stream rises over the word and lands as
the dot of its i, in teal. On dark backgrounds the colors lighten and the
word is white.

The word is Montserrat SemiBold, upright and lowercase, as in the logos of
SIFT and its other projects, converted to outlines, so the SVGs need no
font. Montserrat is under the SIL Open Font License.

The README links its header images by full URL
(`https://raw.githubusercontent.com/siftech/remmi/main/docs/assets/...`),
since PyPI shows the README away from the repository; a renamed image must
be renamed there too (`tests/test_readme_header.py` checks).

After editing an SVG, render its PNG again at the same size (any SVG
renderer will do), and check both on white and on a dark background.
