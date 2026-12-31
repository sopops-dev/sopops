# Return authorization

**Goal:** The caller gets an accurate return authorization decision and knows the return window and refund method without receiving a premature refund promise.
**When:** The caller asks to return an item, start a return, or get a refund.

## Steps
1. Ask for the caller's order ID
2. Verify the order ID and item eligibility `tool: check_return_eligibility` `required`
3. State the return window and refund method clearly

## Never
- Never promise an instant refund before inspection
