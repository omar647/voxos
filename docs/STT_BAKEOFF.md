# Speech-model bake-off (VoxOS commands)

Word error rate (lower is better), capped at 100% per clip. 20 commands spoken by 4 macOS voices. **chatter**: two other voices talking 5 dB under the speaker. **quiet**: the speaker 24 dB quieter, plus room noise. **noise**: fan-like noise with nobody speaking, so any text is invented. Synthetic voices, so compare the models with each other, not with real-world numbers. Reproduce: `scripts/stt_bakeoff.py`.

| Model | clean | chatter | quiet | noise only | median latency |
|---|---|---|---|---|---|
| whisper-small.en | 6.3% | 20.7% | 4.8% | 0/10 invented | 96 ms |
| whisper-small.en + auto-gain | 6.3% | 20.7% | 5.4% | 0/10 invented | 98 ms |
| whisper-large-v3-turbo | 2.9% | 14.2% | 2.9% | 10/10 invented | 337 ms |
| whisper-large-v3-turbo + auto-gain | 2.9% | 14.2% | 2.9% | 10/10 invented | 339 ms |
| parakeet-tdt-0.6b-v2 | 7.0% | 22.3% | 5.2% | 0/10 invented | 85 ms |
| parakeet-tdt-0.6b-v2 + auto-gain | 7.0% | 22.3% | 4.5% | 0/10 invented | 77 ms |
| **hybrid (default): Parakeet, then Whisper turbo when Parakeet's confidence < 0.85** | 7.0% | **12.3%** | 5.2% | **0/10 invented** | ~80 ms (second pass on 2/20 chatter clips) |

Auto-gain made no measurable difference on these clips. It is kept because real laptop mics (the far-mic case)
are quieter than this synthetic test. Chatter is the largest source of error for every model, so the "Vox" wake word
(ignore what isn't addressed to VoxOS) and a closer mic (AirPods or a headset) matter more than the model choice.
Design ideas (a fast first pass, a second pass on uncertain sentences, auto-gain) follow the Superquill dictation
pipeline.
