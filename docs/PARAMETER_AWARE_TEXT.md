# Parameter-aware text tokens (canonical \`sfcloc\` package)

The canonical package imported by private projects is the repository-root
\`sfcloc/\` tree. It supports fixed-width command parameters and multi-byte glyph
prefixes through optional settings in a game's \`[encoding]\` table:

\`\`\`toml
[encoding]
table = "encoding/ja.tbl"

[encoding.command_args]
"0x05" = 1

[encoding.prefix_args]
"0x01" = 1
\`\`\`

\`command_args\` maps a one-byte command to the number of following raw parameter
bytes. If the source table contains \`05=<NAME>\`, bytes \`05 00\` decode as the
single token \`<NAME:00>\`. A command without a named table entry decodes as
\`<$05:00>\`. Both token forms encode back to the original bytes. Missing or
incorrectly sized arguments are rejected.

\`prefix_args\` maps a lead byte to the number of trailing bytes in a multi-byte
glyph. If the complete code is in the table, it decodes to the glyph; otherwise
it is preserved as a raw token such as \`<$0100>\`. A prefix must have at least
one trailing byte.

The terminator-aware extractor advances by complete table, command, and prefix
tokens. A terminator byte inside a command argument or DBCS trailing byte is
therefore data, not a message boundary. Truncated tokens are rejected.

The extractor rejects ambiguous configurations:
- The first terminator byte cannot also be a configured command or prefix lead.
- The terminator cannot be a proper prefix of a multi-byte table token, nor can
  it itself be a proper prefix of the terminator.

The widths describe byte grammar only. They do not establish the runtime meaning
of a command, whether a lead byte is safe to allocate, or where the game reads
the data. Verify every mapping against the exact ROM revision and emulator traces
before enabling it. Existing calls to \`Table.parse\`, \`Table.load\`, and
\`extract_region\` remain source-compatible when these settings are omitted.

The public \`nextgen/sfcloc\` snapshot has matching coverage; the private
\`nextgen/engine\` submodule imports the canonical repository-root \`sfcloc\`
package, so keep both copies synchronized when changing this feature.
