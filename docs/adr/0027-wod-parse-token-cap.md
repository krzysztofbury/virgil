# 0027: The WOD parse asks for a generous output cap

## Context

The WOD parse is the most output-hungry call in the app: one entry per round
turns a note such as "amrap 20 minutes, 7 series, 5x pull up, 10x push ups, 15
squats" with a warm-up and six snatch singles into about 28 entries, roughly
1200 output tokens of JSON. It was the only structured call that set neither a
thinking level nor a token cap. Against `gemini/gemini-3-pro-preview` with a
4096 cap, the answer came back cut off after 837 characters, mid-object, and 25
correctly parsed movements were lost with it.

## Decision

- `call_llm` always sends an effort (the user's Settings choice, default
  medium), so LiteLLM never omits `thinkingConfig` and Gemini 3 never falls
  back to its own default level (high on Pro), which had consumed nearly the
  whole allowance. A hardcoded "disable" was rejected because OpenAI answers
  that value with a 400.
- The effort is a request, never a guarantee: Gemini 3 Pro cannot turn
  thinking off, and LiteLLM clamps the cheapest values to `thinkingLevel`
  'low'. So the cap is generous rather than merely sufficient:
  `max_tokens=16384`. `MAX_WOD_CHARS` (4000) bounds the input, so the output
  is bounded too, and 16384 clears the worst realistic note with thinking
  headroom to spare.

## Consequences

- A cap costs nothing when unused, since only generated tokens are billed;
  one set too low costs the user the whole session.
- Raising the effort setting is safe for this call.
