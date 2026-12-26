# Test results

Everything runs with one command; see the README.

## Real TMS sandbox, with the LLM on
**Final full run (26 December 2026): 108 of 109 scenarios passed.** Each one plays a customer through the two test hooks, then reads the shipment from the TMS to check that the right thing changed and nothing else did.

| Run | Result | Notes |
|---|---|---|
| First | 62 of 69 | See below |
| Second | 72 of 72 | After fixes, with three more return scenarios |
| Final | 108 of 109 | Added long chats, eight customers at once and 29 chats with new wording |

The one failure in the final run was an abusive message that got a different closing reply. It had passed in earlier runs, so the cause was the LLM's changing answer. It is now decided in code and covered by unit tests.

**Deployed site (27 December 2026): 108 of 109 passed** on https://ndr-agent.onrender.com, including all 29 chats with new wording. The one failure was the message containing `<script>` and SQL: the host returned its own "Blocked" page before the request reached the app. The same message passes when the app runs locally.

**New wording:** all 29 chats passed with the LLM on. Rules alone passed 17 of 29 on the first try. We then improved the rules for a few of those messages, mainly opt-outs, before the final run.

What the first run taught us:
- **A wanted parcel was returned.** The customer wrote "no wait, I want it" at the return check. Rules alone handled this, but the run with the LLM did not. The LLM can no longer trigger a return when the plain wording suggests the customer wants the parcel. Unit tests now feed the agent wrong LLM answers on purpose.
- **"No, evening" lost the chosen day.** Fixed: only the time changes.
- **A trick refund message got a vague answer.** Fixed: it is always told we cannot promise refunds.
- **Four prepaid checks were wrong, not the agent.** The TMS reports `PREPAID_PENDING` after the switch.

## Understanding customers, rules only
Extra or wrong TMS writes count as failures. The stand-in TMS fails requests and loses responses at random.

| Set | First try | After fixes |
|---|---|---|
| Pilot pack: 300 samples | 293 (97.7%) | 300 (100%) |
| Paraphrases 1: 45 messages | 34 (75.6%) | 45 (100%) |
| Paraphrases 2: 33 messages | 20 (60.6%) | 33 (100%) |

The first-try numbers on the paraphrases are the fair estimate for new wording without an LLM. The "after fixes" numbers come from sets we tuned on.

## Not tested
- Accuracy with the LLM on a large unseen set (29 chats is a small sample)
- Hindi and Tamil replies have not been reviewed by native speakers
- Load beyond eight customers at the same moment
