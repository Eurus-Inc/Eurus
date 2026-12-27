"""Provider adapters (MBD §12.4). Each one translates our requests into one provider's API. Step 6 has `local` only;
step 11 adds Anthropic and OpenAI. Adapters are pure translators: no routing, budgets or persistence."""
