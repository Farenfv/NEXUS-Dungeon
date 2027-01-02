# Contributing

Use [Issues](https://github.com/Farenfv/NEXUS-Dungeon/issues/new/choose) for reproducible bugs or feature requests and [Discussions](https://github.com/Farenfv/NEXUS-Dungeon/discussions) to share workflows and ask questions. Use the [private reporting route](SECURITY.md) for security issues.

Pull requests are welcome for the app, documentation, the reference client, schemas, and small original scenario or character examples. Open an issue before starting a large change or a new format. App contributions are accepted under the [AGPL-3.0](LICENSE). For contributions, include the component license, confirm you created or may redistribute the material, and list the import or validation checks you ran. Use fictional content. Do not attach private chats, model weights, secrets, someone else’s characters or copyrighted media. Please keep examples suitable for a general audience; scripts in imports are not part of this contribution surface.

Run `python -m unittest discover -s clients/python -v` for client changes. See the [file format guide](docs/FILE-FORMATS.md) and [component licenses](LICENSING.md).

## Your first contribution

- **Playtesters** can start with [one two-turn example](docs/PLAYTEST.md). Tell us about a failed step even if you never reached the story.
- **Writers** can submit a short original scene, two possible actions and a note about what should stay consistent. Use a made-up setting.
- **Translators** can propose a single setup guide. Preserve the button labels players see in the app and include a short review note.
- **Developers** can choose a [good first issue](https://github.com/Farenfv/NEXUS-Dungeon/labels/good%20first%20issue). Check for existing pull requests first. Include the command and result for the area you changed.

## Working on the app

You need Windows 11, Python 3.12 and Node.js.

```powershell
cd backend
py -3.12 -m venv venv
venv\Scripts\python.exe -m pip install -r requirements-dev.txt
npm ci --prefix scripts\script-runtime
venv\Scripts\python.exe -E -m pytest
cd ..\frontend
npm ci
npm run build
cd ..
Get-ChildItem tests\test_*.py | ForEach-Object { backend\venv\Scripts\python.exe -m unittest discover -s tests -p $_.Name }
```

`Start-Nexus-Dungeon.bat` runs the app from source once those steps are done.
