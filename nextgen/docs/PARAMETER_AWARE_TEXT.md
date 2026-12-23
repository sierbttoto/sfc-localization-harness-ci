# Parameter-aware text tokens

The shared `[encoding]` table can declare fixed-width command parameters and
multi-byte prefixes:

```toml
[encoding]
table = "encoding/ja.tbl"

[encoding.command_args]
"0x05" = 1

[encoding.prefix_args]
"0x01" = 1
```

`command_args` maps a one-byte command to the number of following raw parameter
bytes. When the table contains `05=<NAME>`, the raw bytes `05 00` decode as the
single token `<NAME:00>`. If the command has no named table entry, it decodes as
`<$05:00>`. The token must retain its exact arguments when translated; the
encoder rejects missing or incorrectly sized arguments.

`prefix_args` maps a lead byte to the number of trailing bytes in a multi-byte
glyph. If the complete code is present in the table it decodes to its character;
otherwise it becomes a lossless raw token such as `<$0100>`.

The terminator-aware extractor advances by complete table tokens, command tokens,
and prefix tokens. Therefore a terminator byte inside a command argument or DBCS
trail byte does not split a message. Truncated configured tokens are errors rather
than silent partial extraction.

The settings apply to source and generated target tables through the pipeline.
They describe byte widths only; they do not prove a command's runtime meaning or
that a particular prefix is unused. Confirm each mapping from the exact ROM and
runtime evidence before using it.

## Terminator ambiguity

The first byte of a configured terminator must not also be a configured
`command_args` command byte or `prefix_args` lead byte. Such a configuration is
ambiguous at a token boundary and is rejected. Choose a non-conflicting terminator
or prove a different token grammar before extracting the region.

For commands moved to this scheme, use the combined token form (for example
`<NAME:00>`) consistently in translation data. Do not also configure the same
command as a separate `qa.param_tags` token; that legacy parameter-tag path is a
separate compatibility feature.

The shared table validator also rejects a terminator whose byte sequence is a
proper prefix of a multi-byte table entry, or vice versa, unless the table entry
is exactly the terminator token. This catches ambiguous cases even when a legacy
project has not yet declared its multi-byte prefix widths.
