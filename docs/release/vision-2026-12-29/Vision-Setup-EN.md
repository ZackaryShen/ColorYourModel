# Start with a mesh or add a reference

[中文](Vision-Setup.md) · [English](Vision-Setup-EN.md)

[Summary](Vision-Segmentation-EN.md) · **Getting started** · [Everyday objects](Vision-Mesh-Benchmark-EN.md) · [Characters](Vision-Characters-EN.md) · [Previous experiments](Vision-History-EN.md) · [Release checks](Vision-Release-EN.md) · [All 26 scores](Vision-Per-Object-EN.md)

## Choose a workflow

Use the gear in the bottom status bar to open **Preferences → Experimental features → Reference-guided regions**. Import a mesh, show all regions and select **◉** on the left. Start with the local preview in **Semantic regions**. The feature is off by default.

| Available material | Action | What to expect |
|---|---|---|
| A mesh, fully offline | Choose **Segment mesh locally** | Rotate and select geometric proposals. This step makes no vision request |
| A mesh, with AI | After the local preview, first-time users choose **Configure mesh recognition**. Close settings after setup and select **Identify mesh parts with AI** | Suggested names and optional splits, merges and items to review |
| One photo | Use a clear image from a similar angle as the primary view | The image can supply attributes and colour cues. Check occlusion, mirroring and placement |
| Multiple photos | Add up to five images, choose a primary image and label the angles | Other views help check identities. Different variants or incompatible views can degrade results |
| Panda markings | Switch to **Panda eye patches** and adjust positions and contours | Confirm only selected suggestions. Coarse triangle edges may remain visible |

For photos, choose **+ Add reference images**, pick a photo with **Set primary**, orient the mesh and choose **Suggest semantic regions**. In panda mode add a photo first and use **Extract dark contours locally** or **Suggest with vision AI**. Switching modes, adding images or changing the primary discards an unconfirmed preview.

**AI without photos still transmits images.** The provider receives renders of the mesh and details, IDs, relative bounds, seams, support sections, possible limb connections and local bend angles. This path excludes source mesh files and external photos. Mesh analysis uses up to three rounds. Gateway compatibility retries may generate extra requests. AI photo analysis sends the chosen images and model views. Adding an image or extracting contours locally keeps the photos on the device. For confidential work, stay in the local geometry step.

## Connect a model

Open **⚙ Vision providers** at the top right to find the Provider manager. A provider receives visual inputs and returns suggestions. Check the destination, try the colour test, then select **Save configuration**. After saving, click **← Back to regions** at the top right or press Esc to close the settings panel and enable analysis. The bottom **Cancel** button closes the entire dialog. The test only checks whether this combination reads the colours as requested. Specific objects need a separate trial.

| Route | Setup | What we verified |
|---|---|---|
| Astra · Codex CLI | Install and sign in locally. Choose a vision model available to your account. If automatic lookup fails, enter the full path to a trusted executable without arguments | Live colour checks under a restricted macOS search path and separate mesh trials. Requires sign-in and available quota |
| OpenAI compatible | Pick a preset or create a profile. Enter the API prefix, model ID and key as needed. The model must accept image input via Chat Completions | Local protocol regression tests passed. Archived DeepSeek results apply to the gateway tested at the time |
| Anthropic | Choose the dedicated profile. The default base URL is `https://api.anthropic.com/v1`. Enter an available model ID and key | Tested multiple images, authentication headers and stop states against a local Messages fixture. No paid live account test |
| Local service | Select LM Studio, Ollama or a custom compatible endpoint. Load a vision model and confirm its port and ID | Configuration is supported. Verify image input and structured output for each model |

For the restricted Astra adapter, see [Codex non-interactive mode](https://developers.openai.com/codex/noninteractive/) and [configuration](https://developers.openai.com/codex/config-reference/). The Anthropic profile follows the documentation for [image input](https://platform.claude.com/docs/en/build-with-claude/vision), [model IDs](https://platform.claude.com/docs/en/models/overview) and [stop reasons](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons). Presets provide starting values. Access depends on the provider and account.

## Review before confirming

1. Rotate to inspect the back and areas of contact. A hand touching a knee, a shoe against a trouser leg or a shell touching a side panel can cross a proposed boundary.
2. Check each name, selected area, split and merge separately. Identical names can belong to distinct parts. The mesh preview initially selects up to 100 regions by face count. Small regions may be unchecked. **Select remaining named regions** appears when there are missing named regions. It preserves selected unnamed regions and reselects named regions you manually unchecked.
3. Preview one split at a time. Watch for a loss of correct regions. For a doubtful part, retain the original, change the angle or select it manually.
4. Confirmation writes every checked region, including unnamed ones, to the active model. Other faces retain their previous labels. You can undo this operation. Choose Cancel for a preview only. Preview colours distinguish proposals. An untextured mesh cannot identify the original paint scheme or recover the author's parametric model.

## What happened in the packaged app

We opened build `0c51819` on macOS arm64 with the English interface and an authenticated Astra profile. The colour check passed. We used no reference photos. These additional UI checks used single-object 3MF files with the benchmark vertices and native face order of N21 and S11, without labels. They add no new test objects and leave the benchmark answers unchanged.

**Six-colour cube.** The repository sample `paint_color_sample.3mf` had 12 triangles and six painted regions. Geometry produced one candidate. After two rounds AI called it `cube` and found no separable join. Confirm stayed disabled. Cancelling preserved all six original regions. A colour boundary may exist only in the paint.

**N21 flashlight.** The 640 triangles formed 17 initial groups. Stopping the first analysis preserved all local selections. Three rounds on retry produced six agreed names, nine entries for review and two unnamed groups. Accepting a five-way shaft merge lowered the preview count from 17 to 13. Removing one member and reselecting named groups left that merge off. We re-enabled it and confirmed 244 shaft faces and 80 collar faces. Undo, redo and undo restored counts of 1, 13 and 1. The head remained fragmented.

**S11 cabinet.** The mesh had 10,626 triangles, 133 candidates and 100 checked by default. Three rounds produced five agreed names and five items for review. Clearing the selection and choosing the right door highlighted the door panel without its knob in the displayed view. Confirming only the body, both doors, base molding and top panel assigned 434 faces. The other 10,192 kept the original region, bringing the total to six. Undo restored one region. These triangle counts cannot establish surface coverage.

**Why do the replays below differ?** Saved responses from the Chinese batch offered two N21 merges, leaving nine regions after accepting both, and eight active S11 names. This English desktop run gave one merge and five names. The language, import and viewing environment differed, and model output varies. We cannot attribute the difference to language alone. Replaying an identical response can establish repeatable processing. Fresh predictions still require review.

## Troubleshooting

- **Missing entry point**. Check the experiment switch, active mesh and hidden regions. Run local segmentation and configure a provider if prompted. Close settings if the controls are greyed out.
- **Failed colour check**. Check the protocol, model access, sign-in and image support. A single failure can also be a colour-reading error. For Astra, specify the executable path if needed. Older CLIs missing required restrictions stop the operation.
- **Unsaved profile**. Read the save feedback. If the key could not be read, choose **Retry loading key** first. macOS uses Keychain and Windows uses Credential Manager. Clear the key and save to remove it. If cleanup is pending, save again. Key persistence on other systems remains unsupported.
- **Long wait**. Stop this check or analysis. A provider may still process or charge for requests it already received. Check service status before retrying or continue with local geometry.
- **Untrusted images**. Do not submit them. Use trusted executables and services, preferably over HTTPS. Remote plain HTTP requires explicit opt-in and transmits images and credentials in clear text.

---

← [Summary](Vision-Segmentation-EN.md)　·　[Everyday objects](Vision-Mesh-Benchmark-EN.md) →
