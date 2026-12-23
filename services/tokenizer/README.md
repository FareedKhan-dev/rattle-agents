# Tokenizer

Part 12 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#tokenizer) · called from Python as `Tokenizer`

A long chat is turned into tokens again on every turn, though only its end is new. This tokenizer remembers where the last control token stands, and encodes only the text after it.

<div align="center"><img src="../../docs/images/tail.gif" width="780" alt="A growing chat as a strip of ids: one way encodes all of it on every turn, ours only the end"></div>

## Use it

```python
from rattle_agents import Tokenizer

with Tokenizer() as tokenizer:
    print(tokenizer.encode("Hello, agents"))
    chat = tokenizer.session()
    chat.append("<|im_start|>user\nHello<|im_end|>\n")
    added = chat.append("<|im_start|>assistant\nHi")
    print(added.stand, "ids stand,", len(added.new), "are new")
    print(tokenizer.decode(chat.ids))
```

```text
[9419, 11, 12636]
6 ids stand, 4 are new
<|im_start|>user
Hello<|im_end|>
<|im_start|>assistant
Hi
```

It is the tokenizer of Qwen3.5. Another model needs its own table and its own rules for splitting a text.

## What is proved

- No input can crash it, short of running out of memory or stack.
- The work on every request ends, whatever the request holds.
- Its only system calls are `read`, and `write` on its own output, besides asking for memory and waiting on locks. It cannot open a file or reach the network.

The program is 433 lines of Rattle, and its proofs are 84 more.

## What is tested and measured

- That its ids equal Hugging Face's, for whole texts and after every addition.

## The race

Against Hugging Face's `tokenizers` on the whole text. At turn 50 it takes 1.5 ms against 143, and the ids are equal in all 20 transcripts. Verdict: **ahead**. [How it was run](../../docs/races.md#tokenizer).

## The protocol

```text
The protocol: each request is an 8-byte little-endian length and the request, one letter and its body:
- `E`: one flag byte (1 splits out added tokens, as Hugging Face's `encode` does; 0 encodes the text as plain
  text, as a chat renderer needs for message content), then the text. Reply `I`, the id count, then the ids.
- `N`: the same body. Reply `C` and the id count.
- `D`: ids. Reply `S`, the byte count, then the bytes.
- `A`: a session key (8 bytes), then text to append (a new key starts a session). Reply `A`, how many of the
  session's ids still stand, how many new ids follow, the new ids, then the session's id count.
- `F`: a session key. Reply `F`, after the session is gone.
Numbers in replies are 8 bytes and ids 4 bytes, least significant first. A request that cannot be answered gets
`X` and one reason byte (1: not UTF-8, 2: not a request, 3: an id that is no token, 4: too many sessions); an
append that is refused leaves its session as it was. Every reply is framed by its 8-byte length. A request
length past the cap gets the framed reply `B`, and the service stops.
```

## Check it yourself

```bash
scripts/prove.sh tokenizer                                   # check its proofs and build it again
python3 scripts/planted_bugs.py tokenizer                    # plant the bugs below, one at a time
python3 scripts/system_calls.py tokenizer                    # watch its system calls with strace
python3 scripts/reference_checks.py --huggingface tokenizer  # random work against a reference in Python
python3 scripts/race.py setup tokenizer                      # fetch what its race needs
python3 scripts/race.py run tokenizer                        # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: replies written to standard error | refused in `write_all` |
| Ids read in steps of 4 from a body that may end 1 to 3 bytes short | refused in `ids_of` |
| The kept-ids scan that never moves | refused in `append_reply` |
| A request loop that forgets the 8-byte length, so an empty request is read forever | refused in `answer_ready` |
