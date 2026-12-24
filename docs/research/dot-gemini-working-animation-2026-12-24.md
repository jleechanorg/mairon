# jlc-mini and Gemini Agent working animations

Research date: 2026-12-24.  
Question: reverse-engineer the working animations of ChatGPT Dot `jlc-mini` and Gemini Agent from the 12:57 PT screen recording, live browser DOM/CSS/JS, and first-party sources.

Tavily `web_search` / `web_extract` were not used. Fresh lookup used Aside, `curl`, and first-party page fetches. Search snippets were treated as leads only.

## Recording

The file on disk is:

`/Users/jleechan/Desktop/Screen Recording 2026-12-24 at 12.57.27 PM.mov`

The space before `PM` is U+202F NARROW NO-BREAK SPACE. Duration from `ffprobe`: 22.85s. Frames were extracted at 2 fps and 4 fps.

Observed sequence:

1. Aside tab `chatgpt.com` / `jlc-mini`. Header avatar is a blue water-drop character. Across 4 fps crops the pose changes: eyes open/closed, mouth, and arm wave. Chat text itself is static in those frames.
2. Activity panel opens. Yellow “Needs attention” dots are status markers, not the working animation.
3. Tab switches to `gemini.google.com`. Header mark is the multicolor Gemini sparkle. Crops show the sparkle changing color balance and silhouette across frames.

## jlc-mini / ChatGPT Dot

### Live DOM, 2026-12-24 ~13:05 PT

On `https://chatgpt.com/dots/...` titled `jlc-mini`, build `d9464da645b692c50ee9721f48c26ad8b8a39883`:

```html
<div class="M29keLFA ay5_cVOY"
     data-codex-pet-asset-ref="dewey"
     data-codex-pet-id="dewey"
     data-codex-pet-state="idle"
     style="background-image: url('/cdn/assets/startup-v2/optimized/assets/dewey-spritesheet-v5.d2cb68dd15.webp');
            background-size: 800% 1100%;
            background-position: 0% 0%;">
```

The visible avatar is a CSS sprite, not a GIF, Lottie, or Rive file. Live samples over 1.2s while idle stayed at `data-codex-pet-state="idle"` and `background-position: 0% 0%`. `data-reduced-motion` was `false`.

A separate chat working indicator exists:

```html
<div class="typing-indicator" data-visible="false" data-activity-inline="true" role="status">
  <div class="working-indicator" data-visible="false">
    <div class="typing-bubble" data-inline="true" data-active="false">
      <span class="typing-dots"><span></span><span></span><span></span></span>
    </div>
  </div>
</div>
```

At inspection time the Dot was idle, so the typing indicator was hidden.

### Spritesheet

Primary asset:

`https://chatgpt.com/cdn/assets/startup-v2/optimized/assets/dewey-spritesheet-v5.d2cb68dd15.webp`

Verified locally: WebP, 1536×2288 RGBA. `background-size: 800% 1100%` means an 8×11 grid of 192×208 cells.

Visible rows in the decoded sheet:

| Row | Apparent action |
|---|---|
| 0 | Idle blink / smile |
| 1–2 | Walk cycle |
| 3 | Wave |
| 4 | Jump / celebrate |
| 5 | Surprise |
| 6 | Sad / uneasy |
| 7 | Laptop / working |
| 8 | Happy wave |
| 9–10 | Extra idle / walk frames |

The recording’s pose changes match this sheet. The laptop row is the working pose.

`snow-blossie.8e3ecdb39a.png` is a different 512×512 cloud character, not the jlc-mini avatar.

### Typing / working CSS

Source: `https://chatgpt.com/cdn/assets/startup-v2/optimized/assets/async/0669526c93ac.css`

Verified rules:

- `.typing-dots > span` are  circles with staggered `--dot-offset`.
- When `.typing-bubble[data-active=true]`, each dot runs `animation: typing-bubble-opacity var(--typing-cycle-duration, 1s) step-end var(--dot-delay) infinite`.
- `@keyframes typing-bubble-opacity` pulses opacity from about 0.3 down to 0.2 and back.
- `.working-indicator[data-visible=true]` fades in over `--typing-enter-duration` (default 0.18s).
- `@keyframes working-status-enter` is an opacity enter.
- Reduced-motion disables the typing-indicator transition.

This is the in-thread “working” bubble. The header pet is a separate sprite.

### Gap

The live ChatGPT document did not expose `.js` bundle URLs in the current DOM snapshot, so the exact JS that advances `background-position` and sets `data-codex-pet-state` was not recovered. The state attribute and spritesheet are verified. The frame timer is inferred from the recording, not from recovered source.

## Gemini Agent

### Live DOM, 2026-12-24 ~13:05 PT

On `https://gemini.google.com/agent`:

- Header control: `button[data-testid=vega-thinking-header]`
- Working label observed: `aria-label="Working on it, open activity"`
- Inner mark: `span[data-testid=vega-squish]` at 56×56 CSS px
- Child canvas: `canvas[aria-hidden=true]` with backing store 339×339, displayed larger and centered with `translate3d`
- `canvas.getContext('webgl2')` reported the context was already created (`webgl2-already`)

MDC circular progress animations (`mdc-circular-progress-*-spin`, 1.333s / 5.332s) are also present on the page. Those are Material spinner keyframes, not the header sparkle.

### First-party JS

Downloaded from `https://www.gstatic.com/bg3/boq-bard-web/islands/assets/`:

- `shared-257f9240-BCViVrUd.js` (362,437 bytes)

Verified symbols and behavior in that bundle:

- `VegaPresenceProvider`
- `useVegaSquishRenderer must be used within a VegaPresenceProvider`
- `syncTurnActivity({phase, turnId})`
- `data-testid: vega-squish` and `vega-squish-slot`
- Renderer creates `document.createElement('canvas')`, `aria-hidden=true`
- `applyFrame(e)` draws only when the frame is visible; character name `spark` is special-cased
- Init options include `mood`, `initialMotion`, `initialCharacter`, `cursorGazeEnabled`, `onGlowFrame`
- `attach` / `detach` bind the renderer to the slot

This is a canvas character renderer named Vega/spark, driven by turn phase. It is not a CSS sprite.

### Official docs

- [Use Gemini Apps](https://support.google.com/gemini/answer/13275745), fetched 2026-12-24: Agent is a continuous chat in the sidebar. The page does not document the sparkle animation.
- [Manage your tasks & workflows in Gemini Apps](https://support.google.com/gemini/answer/16596215), fetched 2026-12-24: Agent Activity view and compact browser preview. No animation implementation details.
- `https://gemini.google/agent/` returned 404.
- `https://blog.google/products/gemini/gemini-agent/` returned 404.

## ChatGPT / OpenAI docs

- [Agentic tools in ChatGPT](https://help.openai.com/en/articles/11752874-chatgpt-agent), fetched 2026-12-24, “Updated: 2 days ago”: current Chat/Work/Codex agent docs. No Dot spritesheet or typing-dot spec.
- [Introducing ChatGPT agent](https://openai.com/index/introducing-chatgpt-agent/), dated July 17, 2025, marked outdated on the page. Historical launch post only.
- `https://help.openai.com/en/articles/chatgpt-agent` and `https://help.openai.com/en/articles/chatgpt-dots` returned 404.

## Conclusion

Yes, both working animations can be reverse-engineered from the live pages.

- **jlc-mini:** CSS spritesheet pet `dewey` (`dewey-spritesheet-v5`), state on `data-codex-pet-state`, plus a separate three-dot `typing-indicator` / `working-indicator` in the thread.
- **Gemini Agent:** Vega `spark` character rendered to a WebGL2 canvas under `vega-thinking-header` / `vega-squish`, updated from turn `phase`.

Confidence: high for the visual systems and the cited DOM/CSS/JS. Medium for the unrecovered ChatGPT sprite-timer JS.
