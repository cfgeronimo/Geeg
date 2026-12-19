# GHQ art drop-ins (clean list item 21)

The console draws everything itself in a flat, semi-realistic isometric style. Drop a PNG into a
folder here and the console uses it instead of its own drawing the next time it loads. Nothing
needs building: GHQ serves this folder at `/art/` and lists it at `/art/manifest.json`.

Files named `_placeholder.png` show the size and shape only. The console never draws them.

| Folder | Size (px) | Name the file after | Anchor |
|---|---|---|---|
| `tiles/` | 128 x 64 | a floor pattern: `wood`, `carpet`, `tile`, `check`, `grass`, `rubber`, `plain` | the diamond fills the image |
| `furniture/` | 128 x 128 | an object kind: `desk`, `computer`, `bookshelf`, `terminal`, `whiteboard`, `data_desk`, `bed`, `tv`, ... | the bottom 64 px hold the floor diamond the piece stands on |
| `skin/` | 512 x 768 | a skin tone number, `0` to `5` | feet at the bottom centre |
| `body/` | 512 x 768 | `slim`, `regular`, `broad` | same |
| `outfit/` | 512 x 768 | `shirt`, `hoodie`, `jacket`, `dress`, `overalls` | same |
| `hair/` | 512 x 768 | `short`, `buzz`, `long`, `bun`, `curly`, `ponytail`, `bald` | same |
| `face/` | 512 x 768 | `smile`, `calm`, `focused`, `freckles` | same |
| `accessory/` | 512 x 768 | `glasses`, `headphones`, `cap`, `beanie`, `earrings`, `scarf` | same |

Tinting is done in the app: draw outfits and hair in light grey (about #D0D0D0) and the console
multiplies them by the colour chosen in the character editor, so one file serves every colour.
Skin, faces and accessories are drawn as they are.

Character layers stack in this order: skin, body, outfit, face, hair, accessory. Each layer is the
front view (facing down-left); the console mirrors it for down-right and uses the same file for
the back views, with the face layer left out.

Art must be the owner's own or free to use. Nothing here is downloaded by GHQ.
