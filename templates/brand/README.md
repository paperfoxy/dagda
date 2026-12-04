# Dagda brand marks

- `wordmark.svg`: "DAGDA" with the ogham arrow through it. The header uses it. Letters take the text colour, the arrow `--logo-accent`.
- `mark.svg`: the small mark, for places where the wordmark is too wide. It is a gauge D, and its I-beam stem carries "DAGDA" in ogham. It follows the theme the same way. Include it with `{% include "brand/mark.svg" %}` and size it with CSS.

Fixed-colour copies of the small mark (Cassette colours on a dark tile) are in `static/brand/`. Use them where a theme can't apply, such as the favicon, ntfy notification icons and home-screen icons:
`dagda-mark.svg`, `dagda-mark-192.png`, `dagda-mark-512.png`.
