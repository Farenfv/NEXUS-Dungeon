# Model comparison · What we actually tested

| Setup | Model | Observation |
| --- | --- | --- |
| RTX 5080 16 GB and 32 GB RAM | RPBizkit v2 26B Q4_K_M | First action in a fresh story took 23.0 s. After Undo, the alternate action took 3.6 s. |
| Ryzen 7 5800X3D CPU | Qwen2.5 7B | Separate direct Ollama test at 4K, about 4.4 tokens/s with 8 threads and 3.4 with 4. |

The [CPU test](https://github.com/Farenfv/NEXUS-Dungeon/discussions/13) measured generation rate. The gameplay times measure the whole wait in the reader. Those two measurements answer different questions.

## Which one should I start with?

| Narrator | Download estimate | Starting point |
| --- | --- | --- |
| RPBizkit v2 26B | 17.6 GB | Character fiction on a capable 16 GB GPU and about 32 GB system RAM. Used for the trailer. |
| Kerberos 26B | 17.2 GB | Alternative for suspense on similar hardware. |
| Epigon Delphinus Gamma 12B | 7.4 GB | Roleplay on a 12 GB GPU. |
| Qwen3.5 4B / 9B | 3.3 / 6.6 GB | Smaller choices to test on 8 / 12 GB GPUs. |
| Qwen3 4B Heretic | 2.5 GB | A small CPU option if system memory permits. |
| Qwen2.5 starters | 0.4–4.7 GB | Lower download sizes with a trade-off in writing quality. |

Estimates from the [hardware guide](https://github.com/Farenfv/NEXUS-Dungeon/blob/main/docs/HARDWARE.md). Apart from RPBizkit, these models were not run for this recording. There is no head-to-head ranking here.

## Reproduce the two turns
Use Beta 9, Standard Adventure and a new story. Start with “One coin to cross,” the ferryman says. All you have is a letter addressed to him. You buried him yesterday.

Use Do and enter “hand him the letter.” Wait until the response is complete. Choose Undo and type “hold the letter over his flame.” Switch back to the previous version. Time each turn separately from Send until the Stop button disappears. Compare three runs before drawing a conclusion.

The capture used a 90-token reply setting and a request for concise, eerie prose. Story tracking was enabled. The 122,880-token window was configured, with only a few sentences in use. The narrator was already loaded when the capture was prepared. A single pair of turns cannot establish typical latency, a speedup, or performance with a full context window.

[Share results](https://github.com/Farenfv/NEXUS-Dungeon/discussions/13) with the model, memory, GPU, first reply and next reply time. Omit private text.
