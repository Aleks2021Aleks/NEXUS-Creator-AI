# TON USDT payments

## Current implementation

- Network: TON Mainnet.
- Accepted asset: Tether USDt Jetton only.
- Official Jetton master: `EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs`.
- Receiver is configured by `TON_RECEIVER_ADDRESS`.
- Authenticated users can create a monthly (30-day) or yearly (365-day) payment order.
- Each order gets a distinct exact amount using a tiny micro-USDT suffix. The buyer must send the exact six-decimal amount shown in checkout.
- The order is checked against TON Center API v3 incoming Jetton transfers. Receiver, official Jetton master, amount, timestamp, aborted status, and transaction hash are validated.
- A transaction hash can only be credited once. Subscription time is added to an existing active subscription rather than discarded.
- Orders expire after 30 minutes. A transfer included on-chain before expiry can still be credited if the user returns to checkout later.

## Railway variables

Required:
- `TON_RECEIVER_ADDRESS`: the public TON address controlled by the project owner.
- `TON_PAYMENT_NETWORK=mainnet`.

Recommended:
- `TONCENTER_API_KEY`: create a key at https://toncenter.com/ to raise the public API rate limit.

Do not add wallet seed phrases or private keys to Railway or the application. The payment flow only needs a public receiving address.

## Important operational notes

- A buyer must send USDT on TON Mainnet, not USDT on TRON, Ethereum, or another network.
- The exact amount matters. The last six decimal places identify the order.
- The application does not custody or move funds. Payments go directly to the receiving wallet.
- This implementation is an MVP. Before public launch, run end-to-end mainnet tests with a small amount, add monitoring/reconciliation, and review applicable tax, consumer, and crypto-payment requirements.
- Payment status is verified when the authenticated checkout page polls the order endpoint. The browser must remain signed in and revisit the order status for the current implementation to credit the subscription.
