# Pickup order lookup

**Goal:** The caller knows whether their pickup order is ready, based on the order lookup result, without exposing any other customer's information.
**When:** The caller asks about an order pickup, order status, or curbside pickup.

## Steps
1. Ask for the caller's order number
2. Look up the order number in the pickup system `tool: lookup_order` `required`
3. Confirm the pickup status and pickup bay or counter for the caller

## Never
- Never give out another customer's address or personal details
