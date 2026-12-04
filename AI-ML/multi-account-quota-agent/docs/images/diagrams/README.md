# Diagram generators

The three pictures in `docs/images/` are drawn by the scripts in this folder:

| Script | Picture | Used in |
|---|---|---|
| `architecture.py` | `docs/images/architecture.png` | README.md and docs/ARCHITECTURE.md |
| `accounts_and_organizations.py` | `docs/images/accounts-and-organizations.png` | README.md |
| `scan_and_audit_flow.py` | `docs/images/scan-and-audit-flow.png` | docs/ARCHITECTURE.md |

The PNG files are committed. You do not need the scripts, Python packages or Graphviz to read the documents, and a
change to a document never needs a new picture. Only a contributor who changes a picture needs the steps below.

## Regenerate a picture

1. Install Graphviz so that the `dot` and `neato` programs are on the `PATH` (for example `brew install graphviz` or
   `sudo apt-get install graphviz`).
2. Install the Python package: `pip install diagrams==0.25.1`. The pictures were drawn with version 0.25.1 on Python 3.13.
3. From the solution folder (the folder that contains `package.json`, for example `AI-ML/multi-account-quota-agent`), run one
   script, or all three:

```bash
python docs/images/diagrams/architecture.py docs/images
python docs/images/diagrams/accounts_and_organizations.py docs/images
python docs/images/diagrams/scan_and_audit_flow.py docs/images
```

The argument is the output directory. Without it, the script writes to `docs/images`, the parent of this folder. Each
script writes one PNG with a fixed name and a fixed pixel size (architecture 2892 by 1777, accounts and organizations
2069 by 1337, scan and audit flow 2301 by 1541). The nodes sit at fixed positions and the layout engine is `neato`, so a
re-run gives the same picture. A different version of Graphviz or of the package may draw a slightly different one.

## Icons and licenses

The icons are AWS architecture icons that come bundled with the `diagrams` package (version 0.25.1). AWS publishes
its icons for architecture diagrams at https://aws.amazon.com/architecture/icons/. The MIT license of the `diagrams`
package (see https://github.com/mingrammer/diagrams) covers the package code, not the icons. Compare the icons with the
current AWS icon set before you redraw a picture, because a package can ship older icons. The scripts are licensed
under MIT-0, like the rest of this solution. The generated PNG files are not compiled artifacts of the application; they are documentation images.

## After a change

Keep the alt text of each image and the numbered list under it, in README.md and docs/ARCHITECTURE.md, in step with the
nodes and numbers of the picture. `python -m pytest scripts/tests/test_published_docs.py` checks that every picture
exists, that its pixel size is inside the expected range, that each image in the documents has an alt text, and that the
scripts carry the license header.
