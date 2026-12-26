# Discovery note: rescuing failed deliveries

Sources: client brief (Ritu Malhotra), kick-off call (Ritu, Karan, Fatima), TMS docs, and the 2,000 sample NDR events.

## Problem
About 18% of cash-on-delivery shipments fail on the first attempt. A 40-person desk calls customers from a spreadsheet and reaches about 35% of them, usually after the courier has marked the parcel for return. Each return costs the brand ₹150 to ₹200, and brands are leaving over it.

## Users
| User | Needs |
|---|---|
| Customer | Fix the delivery fast, in their own language |
| Fatima's NDR desk | See every conversation, take over, and get the customers who don't reply |
| Ritu, Head of Last-Mile | Number rescued, cost per rescue, no broken promises |
| Karan, TMS engineer | No double bookings, no overload |
| Brands | Lower RTO, no discounts offered in their name |

## What the 2,000 events show
| Reason | Share |
|---|---|
| Customer not reachable | 37.9% |
| Address issue | 23.1% |
| Asked for later delivery | 13.5% |
| Refused (about half say "not ordered") | 13.3% |
| Cash not ready | 12.3% |

- 31% have no preferred language. We open in the one most common for the city, then follow the customer.
- About half are already on attempt 2, so there may be little time left.

## Success metrics (4 weeks)
| Metric | Today | Target | How we measure it |
|---|---|---|---|
| RTO rate, pilot brands | 31% | Below 24% | Returned / shipped COD orders; client to confirm the base |
| Re-attempt success | Not given | Above 70% | Delivered / re-attempts we booked |
| Median time to resolve | Not given | Under 2 hours | First message to outcome |
| Contacted within 30 minutes | Not given | Every customer | Failed attempt to first message |
| Cost per rescue | Not given | Under ₹10 | LLM and messaging cost / rescued shipments |
| Double-booked re-attempts | It has happened | 0 | TMS timeline check |

The console's "rescued" means a fix was saved in the TMS. It does not prove the parcel was delivered.

## In scope
New slot, corrected address with pincode check, prepaid switch, confirmed return, opt-out, one reminder then the desk, console with takeover, cost per rescue.

## Out of scope for the pilot
Refunds and discounts, taking payments (the TMS sends the link), courier routing, voice calls, and live WhatsApp numbers, which need business approval.

## Conflicts and how we settled them
| Conflict | Decision |
|---|---|
| "Reach everyone within 30 minutes" but failures are logged at night too | First messages go out 9:00 to 21:00 only, so night failures miss the target. **Ritu to confirm.** |
| Webhook exists, but Karan says it drops events | Poll always; the webhook only makes it faster |
| "If they insist, mark RTO", but "sometimes the brother ordered it" | Ask once to confirm, then return it without arguing |
| Desk needs house number, landmark and pincode, but customers skip the landmark | Ask for all three; do not block on the landmark |
| Does a corrected address book a new attempt? Not stated | Save the address only, then offer a slot. **Karan to confirm.** |

## Risks
| Risk | What we do |
|---|---|
| Double booking after a lost response | Store the write first; resend with the same Idempotency-Key |
| Wrong reschedule | Customer confirms a read-back; dates are checked in code |
| Discount or refund promised | Replies are fixed text; the LLM only labels messages |
| Phone or address in third-party AI logs | Phones, names and pincodes are masked; recognised addresses are not sent |
| Messaging after STOP | Checked before everything else, stored locally and in the TMS |
| Customer's wording not understood | Nothing is written; after three tries the desk gets it |
