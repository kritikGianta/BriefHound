# GSAP 3.15.1 (vendored)

`gsap.min.js` and `ScrollTrigger.min.js` are copied unmodified from the `gsap@3.15.1` npm package
(`dist/`). They are self-hosted so the Content-Security-Policy can stay `script-src 'self'` with no
CDN and no build step.

Licence: GreenSock's standard "no charge" licence, free including commercial use:
https://gsap.com/standard-license. Copyright (c) 2008-2026, GreenSock. All rights reserved.

To update: `npm pack gsap@<version>`, extract it, copy the two files from `package/dist/`, and
update the version here and in `index.html` / `briefs.html` if the file names change.
