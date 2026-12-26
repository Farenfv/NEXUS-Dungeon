"""Validate comparison graphs in the installed ComfyUI Python without loading weights.

Run with the portable ComfyUI Python, -E -B. This does not bind a port,
launch a server or call a node's execution method. Missing weights receive
flagged schema-only placeholders, never placed in the installed model store.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))  # Windows embedded Python uses ._pth
from compare_illustrations import FLUX3, KLEIN, MODELS, QWEN, build_graph, inventory, make_plan, renders


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--comfy', type=Path, required=True, help='installed ComfyUI source directory')
    parser.add_argument('--workdir', type=Path, required=True)
    parser.add_argument('--challenger', choices=(KLEIN, FLUX3), default=KLEIN)
    args = parser.parse_args()
    comfy, root = args.comfy.resolve(), args.workdir.resolve()
    if not (comfy / 'comfy' / 'options.py').is_file():
        parser.error('--comfy must identify an installed ComfyUI source directory')
    repo = Path(__file__).resolve().parents[2]
    if comfy.parent in (root, *root.parents) or repo in (root, *root.parents):
        parser.error('use a fresh scratch directory outside ComfyUI and the repo')
    root.mkdir(parents=True, exist_ok=False)
    # Windows asyncio initializes an internal loopback socketpair; create it
    # before installing the deny hook so the actual probe cannot open sockets.
    runner = asyncio.Runner()
    runner.get_loop()
    os.environ.update(CUDA_VISIBLE_DEVICES='-1', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
                      HF_HOME=str(root / 'hf'), TORCH_HOME=str(root / 'torch'))
    sys.dont_write_bytecode = True
    def guard(event, _args):
        if event in ('socket.getaddrinfo', 'socket.connect', 'socket.bind', 'socket.sendto', 'subprocess.Popen'):
            raise RuntimeError(f'network/process operation blocked: {event}')
    sys.addaudithook(guard)
    sys.path.insert(0, str(comfy))
    sys.argv = [sys.argv[0], '--cpu', '--base-directory', str(root), '--disable-api-nodes', '--disable-all-custom-nodes']
    from comfy import options
    options.enable_args_parsing()
    import torch
    def deny_cuda(*_args, **_kwargs):
        raise RuntimeError('CUDA initialization blocked by CPU schema probe')
    torch.cuda._lazy_init = deny_cuda
    import execution
    import folder_paths
    import nodes
    from comfy import model_management
    from PIL import Image
    if model_management.get_torch_device().type != 'cpu' or torch.cuda.is_initialized():
        raise RuntimeError('expected CPU and no CUDA context')

    state = inventory(comfy / 'models')
    missing = {}
    for engine in (QWEN, args.challenger):
        files = MODELS[engine]
        missing[engine] = []
        for category, name in files.items():
            installed = comfy / 'models' / category
            if (installed / name).is_file():
                folder_paths.add_model_folder_path(category, str(installed))
            else:
                stub = root / 'models' / category / name
                stub.parent.mkdir(parents=True, exist_ok=True)
                stub.touch()
                missing[engine].append(name)
    inputs = root / 'input'
    inputs.mkdir(exist_ok=True)
    folder_paths.set_input_directory(str(inputs))
    for name in ('mara', 'tobin'):
        Image.new('RGB', (16, 16), (170, 45, 30)).save(inputs / f'nexus-compare-{name}.png')

    async def check():
        await nodes.init_extra_nodes(init_custom_nodes=False, init_api_nodes=False)
        if not await nodes.load_custom_node(str(comfy / 'custom_nodes' / 'ComfyUI-GGUF')):
            raise RuntimeError('existing ComfyUI-GGUF failed to import')
        plan = make_plan(43127, 'review', args.challenger)
        first_pair = make_plan(43127, 'smoke', args.challenger, first_pair=True)
        verdicts = {}
        for name, selected in [('review', plan), ('first-pair', first_pair)]:
            for row in renders(selected):
                key = f'{name}/{row["id"]}'
                graph = build_graph(row)
                valid, error, outputs, problems = await execution.validate_prompt(key, graph, None)
                verdicts[key] = dict(engine=row['engine'], valid=valid and not problems, outputs=outputs)
                if error or problems:
                    verdicts[key].update(error=error, node_errors=problems)
        return verdicts, {n: n in nodes.NODE_CLASS_MAPPINGS for n in ('TextEncodeQwenImageEditPlus', 'TextEncodeQwenImage21')}

    with runner:
        verdicts, extra = runner.run(check())
    if torch.cuda.is_initialized():
        raise RuntimeError('unexpected CUDA initialization')
    report = dict(device='cpu', cuda_initialized=False, model_weights_loaded=False, sizes=state,
                  schema_only_placeholders=missing, other_nodes=extra, graphs=verdicts)
    (root / 'schema-report.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')
    print(json.dumps(dict(torch=torch.__version__, cpu=True, graph_checks=len(verdicts),
                          passed=sum(v['valid'] for v in verdicts.values()), missing=missing, extra_nodes=extra)))
    return 0 if all(v['valid'] for v in verdicts.values()) else 1


if __name__ == '__main__':
    sys.exit(main())
