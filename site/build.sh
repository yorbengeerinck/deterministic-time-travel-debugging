#!/bin/sh
# Build the website into the directory given as $1 (default _site). Needs pandoc. Run from the repository root.
set -e
out=${1:-_site}
mkdir -p "$out"
page() {  # page SOURCE TARGET TITLE
  sed -E 's/\]\((\.\.\/)?(docs\/)?(how-it-works|features|development-log)\.md/](\3.html/g; s/\]\((\.\.\/)?demo\/README\.md/](demo.html/g' "$1" |
    awk 'NR==1 && /^# / {next} {print}' |
    pandoc -f gfm+yaml_metadata_block -t html --template=site/template.html --metadata "title=$3" -o "$out/$2"
}
page site/index.md index.html "Deterministic record and replay for distributed systems"
page docs/how-it-works.md how-it-works.html "How it works"
page docs/features.md features.html "Features and options"
page demo/README.md demo.html "Demo: a race, recorded and replayed"
page docs/development-log.md development-log.html "Development log"
cp site/style.css "$out/"
