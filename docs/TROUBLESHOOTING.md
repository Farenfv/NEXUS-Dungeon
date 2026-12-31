# Troubleshooting

| Symptom | First checks |
| --- | --- |
| The reader does not open | Confirm Windows 11 x64, complete Setup, then check whether WebView2 Runtime is installed. Close the launcher completely before retrying. |
| My existing model is not listed | Confirm the server address and port, and check the model in the selected Ollama instance. For a managed instance, open **Models**, check the folder under **Model source**, and then reopen Play. Confirm the underlying files are complete; a tag alone is not enough. |
| The setup download stops | Check free space, provider availability and connectivity. Retry the same Ollama runtime or voice step to reuse eligible staged data; range support varies by host. Or use the [verified manual intake paths](INSTALL-WINDOWS.md#already-have-models). The cache is not shared across every provider/model download. |
| Narration is slow or fails to load | Check the selected model and actual provider device use. CPU offload and larger contexts can increase latency or memory use. Keep the library backup intact while testing with a separate synthetic adventure. |
| Images or voice are unavailable | Confirm the corresponding optional runtime and assets are installed. Check **Images** or voice setup separately; you can still read and write without either. |
| A scenario imports partially | Read the import preview and compatibility notes. Try an original minimal fixture that isolates the missing field; do not run scripts bundled with an import. |
| Update cannot complete | Close NEXUS and its launcher, preserve a private backup, and retry the verified Setup. Do not delete the library or dismiss an integrity mismatch. |

Use the [support worksheet](../SUPPORT.md#copyable-diagnostic-worksheet) if the problem persists. Include only sanitized details; don't attach raw logs or your library.
