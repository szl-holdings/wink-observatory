---
title: WINK Observatory | SZL Holdings
emoji: "🔬"
colorFrom: indigo
colorTo: blue
sdk: docker
app_port: 7860
license: mit
short_description: Python-first research observability with evidence honesty
tags:
- scientific-reproducibility
- python
- gradio
- fastapi
- governed-ai
- c-elegans
datasets:
- SZLHOLDINGS/wink-observatory-data
pinned: true
---

# SZL WINK Observatory

Explore SZL’s public evidence in an interactive Three.js scene. Each fleet node
represents an itemized compute group in a revision-pinned dataset. The worm shape
is a schematic. The readout gives the producer’s capture time and distinguishes
an archived snapshot from current telemetry.

The [dashboard](https://szlholdings-wink-observatory.hf.space/dashboard/) retains
the Python research tools, public literature catalogue and acceptance checks.
The [API](https://szlholdings-wink-observatory.hf.space/docs) exposes public
read-only evidence. The [readiness endpoint](https://szlholdings-wink-observatory.hf.space/readyz)
returns 503 when the public data cannot be verified or producer telemetry is stale.

The Vidal-Gadea Lab at Illinois State University develops **Worm Imaging and
Kinematics (WINK)**. Its [research](https://agvg75.github.io/lab/research.html)
and [resources](https://agvg75.github.io/lab/resources.html) describe that work.
SZL operates this separate public evidence viewer. It displays no lab recordings.

[Source](https://github.com/szl-holdings/wink-observatory) ·
[Public dataset](https://huggingface.co/datasets/SZLHOLDINGS/wink-observatory-data).

SZL’s original WINK source code is licensed under the MIT terms in [LICENSE](LICENSE), included in the source bundle. The bundled Three.js distribution retains its own MIT notice. The shared A11oy Holo-Constellation CSS and JavaScript remain Apache-2.0; see `frontend/vendor/LICENSE.a11oy-apache` and `frontend/vendor/NOTICE.a11oy-holo`. Third-party components retain their respective notices and terms; this source-code metadata does not alter public dataset or research-material rights.
