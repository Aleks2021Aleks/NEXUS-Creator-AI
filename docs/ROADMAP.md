# Product roadmap

## Milestone 1 — Foundation
- [x] Create a dedicated repository and project structure.
- [x] Add FastAPI service, health endpoint, configuration template, and Dockerfile.
- [ ] Add persistent user accounts and secure authentication.
- [ ] Enforce server-side owner access and the 3-day trial lifecycle.
- [ ] Add subscription checkout, webhook verification, and billing portal.

## Milestone 2 — Content studio
- [ ] Niche, language, audience, and target-country settings.
- [ ] Trend/opportunity research with source links and timestamps.
- [ ] AI-generated ideas, hooks, scripts, captions, and hashtags.
- [ ] Image and voice provider adapters.
- [ ] Generation job queue and project history.

## Milestone 3 — Video production
- [ ] FFmpeg rendering pipeline for 9:16 MP4.
- [ ] Subtitle styles, scene timing, transitions, and audio mixing.
- [ ] Object storage for generated assets and exports.
- [ ] Downloadable final videos and reusable templates.

## Milestone 4 — Publishing and analytics
- [ ] Official TikTok and YouTube authorization flows.
- [ ] Platform-compliant publishing where API access is approved.
- [ ] Analytics import and content performance dashboard.

## Commercial rules
- Owner: permanent complimentary access, assigned only by server configuration.
- Trial: 3 days from account registration.
- Monthly: $20 USD.
- Yearly: $199 USD (a $41 saving against $240/year).

## Important implementation notes
- Never trust subscription status, role, or trial expiry sent by the browser.
- Verify payment webhooks and make billing operations idempotent.
- Keep API keys server-side and out of source control.
- Do not promise viral reach; ranking and recommendation systems are outside the platform's control.
- Use official platform APIs and properly licensed media/audio.
