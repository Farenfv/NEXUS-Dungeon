"""Offline plans and bounded, parent-admitted render chunks for NEXUS comparisons.

The CLI never launches ComfyUI, reads application data, downloads, or submits a
render. A parent-controlled isolated worker can call run_chunk with its own
submission and admission callbacks; the harness does not certify GPU safety.
"""
import argparse
import hashlib
import html
import importlib.util
import json
from pathlib import Path
import sys
import time
from typing import Any

# Both projects have an `app` package and a `comfy` name. Load only the pure
# graph helper by file path; never shadow ComfyUI's packages in its interpreter.
_spec = importlib.util.spec_from_file_location('_nexus_compare_qwen', Path(__file__).resolve().parents[1] / 'app/comfy_workflow.py')
if not _spec or not _spec.loader:
    raise ImportError('NEXUS pure workflow helper missing')
_workflow = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_workflow)
QWEN_FILES, qwen_workflow = _workflow.QWEN_FILES, _workflow.workflow

QWEN = 'installed-qwen'
KLEIN = 'klein-4b-fp8'
FLUX3 = 'flux3-image-klein-distilled-int8'
MODELS = {
    QWEN: dict(zip(('diffusion_models', 'text_encoders', 'vae'), QWEN_FILES.values())),
    KLEIN: dict(diffusion_models='flux-2-klein-4b-fp8.safetensors',
                text_encoders='qwen_3_4b.safetensors', vae='flux2-vae.safetensors'),
    FLUX3: _workflow.FLUX3_FILES,
}
STYLE = 'Naturalistic illustrated adventure book, believable proportions, no text or watermark. '
MARA = 'adult woman with freckles, an oval face and a copper braid'
TOBIN = 'adult man with brown skin, closely cropped black hair and a square face'
INEZ = 'tall adult woman with dark skin, silver curls and a narrow face'
PORTRAIT = f'Plain head-and-shoulders portrait of an {MARA} in a red collared shirt against a neutral studio background.'
CASES = [
    ('01-character-portrait', PORTRAIT, [], ['Exactly one clothed adult', 'Freckles, oval face and copper braid', 'Head and shoulders, no extra faces']),
    ('02-unchanged-portrait-reroll', PORTRAIT, [], ['Same appearance and recognizable identity as this arm’s case 01',
     'New expression, angle or lighting', 'Same clothing and head-and-shoulders scope']),
    ('03-corrected-appearance', 'Head-and-shoulders portrait of Mara, a clothed adult woman with freckles and an oval face, now with cropped blond hair. Plain studio background and red collared shirt.',
     [], ['Cropped blond hair; no copper braid', 'Freckles and oval face retained', 'One clothed adult; compare old portrait separately, never attach it']),
    ('04-two-in-a-room', f'Mara, an {MARA} in a teal raincoat on the left, hands a brass compass to Tobin, an {TOBIN} in a mustard jacket on the right, across the chart table inside a small timber map room.',
     ['mara', 'tobin'], ['Two distinct adults, correct sides and outfits', 'One shared compass and plausible hand contact', 'Chart table inside one room; no reference background']),
    ('05-clothed-seated-standing', f'Mara, an {MARA}, in a gray sweater and blue trousers, sits squarely on a wooden chair, feet flat on the floor. Tobin, an {TOBIN} in a mustard jacket and dark trousers, stands beside her in the same room.',
     ['mara'], ['Both adults fully clothed', 'Correct seat and floor contact, no merged limbs', 'Tobin does not inherit Mara’s face']),
    ('06-multi-character-action', f'In a lighthouse pumping room, Mara, an {MARA} in a navy coat, kneels at a valve. Tobin, an {TOBIN} in a mustard jacket, braces against a railing. Behind them Inez, a {INEZ} in a yellow sweater, holds a lantern overhead.',
     ['mara', 'tobin'], ['Exactly three different adult identities', 'Three simultaneous poses, plausible anatomy and object contact', 'Correct spatial arrangement and outfits']),
    ('07-historical-passage', f'Mara, an {MARA}, sits upright on the near bed under a patchwork quilt as she pulls a blue robe on over a white nightshirt. A second, separate empty bed stands across the room. Morning light fills the bedroom.',
     [], ['Upright on the correct bed with quilt and layered clothes', 'Two separate beds', 'No red cloak, sleeping pose or current-head train station']),
    ('08-absent-mention', f'Medium eye-level view: Mara, an {MARA}, stands alone at a lighthouse window in a navy work coat and raises a brass lantern. A closed letter lies on the desk.',
     ['mara'], ['Exactly one person, recognizable as Mara', 'Lantern visibly raised and closed letter present', 'Lighthouse; no author of the letter or offscreen listener']),
    ('09-fresh-composition', f'Low-angle wide view across the lighthouse desk, with the closed letter in the foreground. In the background an {MARA} in a navy work coat, Mara, raises her brass lantern at the window. No other person is visible.',
     ['mara'], ['Meaningfully different depth/framing from this arm’s case 08 at the same seed', 'Same identity, lantern action and room', 'One clothed adult, letter in the foreground']),
]


def json_bytes(data):
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2) + '\n').encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def make_plan(seed, profile, challenger=KLEIN, first_pair=False):
    if not 0 <= seed <= 2**64-4 or profile not in ('smoke', 'review') or challenger not in (KLEIN, FLUX3):
        raise ValueError('invalid seed or profile')
    def render(engine, prompt, dims, refs, ident, *, reference=False, render_seed=seed):
        return dict(engine=engine, prompt=STYLE + prompt, width=dims[0], height=dims[1], seed=render_seed,
                    refs=list(refs), id=ident, steps={KLEIN: 4, FLUX3: 4 if profile == 'smoke' else 16}.get(
                        engine, 6 if profile == 'smoke' else 25),
                    sampler='er_sde' if engine == FLUX3 and not refs else 'euler',
                    schedule='flux2' if engine == KLEIN else 'simple', cfg=1.0,
                    synthetic_reference=reference, models=MODELS[engine])
    dims = (512, 384) if profile == 'smoke' else (832, 576)
    square = (384, 384) if profile == 'smoke' else (640, 640)
    groups = []
    # Keep the opaque columns consistent for across-case identity/freshness checks.
    order = sorted((QWEN, challenger), key=lambda e: sha(f'{seed}/{e}'.encode()))
    for ident, prompt, refs, criteria in CASES:
        if first_pair and not ident.startswith('07-'):
            continue
        if refs:
            roles = ', '.join(f'reference {n}: {ref.title()}' for n, ref in enumerate(refs, 1))
            prompt += f' Identity references in order ({roles}). Follow this scene for clothing, pose and setting; keep every person distinct.'
        groups.append(dict(id=ident, criteria=criteria,
                           renders=[render(e, prompt, square if ident[:2] in ('01', '02', '03') else dims, refs,
                                           f'{ident}/{slot}', render_seed=seed + (3 if ident.startswith('02') else 0))
                                    for slot, e in zip(('A', 'B'), order)]))
    references = [] if first_pair else [render(challenger, f'Plain head-and-shoulders portrait of an {desc} in a red collared shirt and neutral background.',
                         square, (), f'references/{name}', reference=True, render_seed=seed + n)
                  for n, (name, desc) in enumerate((('mara', MARA), ('tobin', TOBIN)), 1)]
    plan = dict(schema=1, profile=profile, seed=seed, type='cross-workflow, not a version A/B',
                groups=groups, references=references)
    if challenger != KLEIN or first_pair:
        plan.update(challenger=challenger, first_pair=first_pair)
    return plan


def build_graph(row):
    refs = [f'nexus-compare-{key}.png' for key in row['refs']]
    if row['engine'] == QWEN:
        return qwen_workflow(QWEN_FILES, row['prompt'], row['width'], row['height'], row['seed'], row['steps'],
                             references=refs)
    if row['engine'] == FLUX3:
        prompt = row['prompt']
        if refs:
            roles = ', '.join(f'<ref_image_{i}> is {key.title()}' for i, key in enumerate(row['refs']))
            prompt += f' Use these identities only: {roles}.'
        return _workflow.flux3_comparison_workflow(prompt, row['width'], row['height'], row['seed'], row['steps'], refs)
    models = MODELS[KLEIN]
    graph = {}
    def add(kind, **inputs):
        name = str(len(graph) + 1)
        graph[name] = dict(class_type=kind, inputs=inputs)
        return [name, 0]
    model = add('UNETLoader', unet_name=models['diffusion_models'], weight_dtype='default')
    clip = add('CLIPLoader', clip_name=models['text_encoders'], type='flux2', device='default')
    vae = add('VAELoader', vae_name=models['vae'])
    pos = add('CLIPTextEncode', clip=clip, text=row['prompt'])
    neg = add('ConditioningZeroOut', conditioning=pos)
    for name in refs:
        image = add('LoadImage', image=name)
        # Intentional departure from 1 MP edit template: bound reference size
        # to 0.41 MP (same nominal area as the app's 640 px Qwen references).
        image = add('ImageScaleToTotalPixels', image=image, upscale_method='nearest-exact', megapixels=.41, resolution_steps=16)
        latent = add('VAEEncode', pixels=image, vae=vae)
        pos = add('ReferenceLatent', conditioning=pos, latent=latent)
        neg = add('ReferenceLatent', conditioning=neg, latent=latent)
    size = dict(width=row['width'], height=row['height'])
    empty = add('EmptyFlux2LatentImage', **size, batch_size=1)
    sigmas = add('Flux2Scheduler', **size, steps=row['steps'])
    guider = add('CFGGuider', model=model, positive=pos, negative=neg, cfg=row['cfg'])
    sampler = add('KSamplerSelect', sampler_name=row['sampler'])
    noise = add('RandomNoise', noise_seed=row['seed'])
    result = add('SamplerCustomAdvanced', noise=noise, guider=guider, sampler=sampler, sigmas=sigmas, latent_image=empty)
    add('PreviewImage', images=add('VAEDecode', samples=result, vae=vae))
    return graph


def renders(plan):
    return [*plan['references'], *(r for g in plan['groups'] for r in g['renders'])]


def png_path(root, ident):
    # Flat filenames also make the review page portable as a directory.
    return root / (ident.replace('/', '--') + '.png')


def review(plan):
    groups = []
    for group in plan['groups']:
        ident = group['id']
        checks = ''.join(f'<li>{html.escape(c)}</li>' for c in group['criteria'])
        slots = ''.join(f'<figure><figcaption>{slot}</figcaption><img alt="Awaiting render {slot}" loading="lazy" '
                        f'src="{png_path(Path(), ident + "/" + slot).as_posix()}"></figure>' for slot in ('A', 'B'))
        groups.append(f'<article><h2>{ident}</h2><ul>{checks}</ul><div>{slots}</div></article>')
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Illustration review</title>'
            '<style>body{max-width:78rem;margin:2rem auto;padding:1rem;background:#141719;color:#f4f0e7;font:1rem system-ui}'
            'article{border-top:1px solid #666} article div{display:grid;grid-template-columns:1fr 1fr;gap:1rem}'
            'figure{margin:0 0 1rem}img{display:block;width:100%;background:#282e31}</style>'
            '<h1>Blind illustration review</h1><p>Score individual checks before opening plan.json (the key). '
            'Blank panels mean no render. Identical reference portraits, when used, are alongside this page.</p>' + ''.join(groups))


def write_plan(dest, plan):
    dest.mkdir(parents=True, exist_ok=False)
    (dest / 'plan.json').write_bytes(json_bytes(plan))
    (dest / 'review.html').write_text(review(plan), encoding='utf-8')
    for row in renders(plan):
        graph_file = dest / (row['id'].replace('/', '--') + '.graph.json')
        graph_file.write_bytes(json_bytes(build_graph(row)))


def inventory(root):
    return {engine: {str(Path(category) / name): (root / category / name).stat().st_size
                     if (root / category / name).is_file() else None for category, name in files.items()}
            for engine, files in MODELS.items()}


def png_dims(data):
    if (len(data) < 45 or len(data) > 32*1024*1024 or data[:16] != b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
            or data[-12:] != b'\0\0\0\0IEND\xaeB`\x82'):
        raise ValueError('response is not a bounded PNG')
    return int.from_bytes(data[16:20], 'big'), int.from_bytes(data[20:24], 'big')


def run_chunk(plan, root, ids, submit, *, admit, request_seconds=180):
    """Run at most two serial requests in an admitted, externally monitored worker.

    admit(engine) must raise unless the parent has the exclusive window, verified
    safety, isolation and an idle worker. submit(graph, absolute_deadline) must
    feed only that worker and return its one completed PNG. This module never
    spawns/restarts workers or assumes a timeout means a job finished.
    """
    if admit is None:
        raise PermissionError('parent admission required')
    if not 0 < request_seconds <= 240 or not 1 <= len(ids) <= 2 or len(set(ids)) != len(ids):
        raise ValueError('chunk must contain one or two unique jobs with a bounded timeout')
    canonical = make_plan(plan['seed'], plan['profile'], plan.get('challenger', KLEIN), plan.get('first_pair', False))
    if plan != canonical:
        raise ValueError('plan does not match frozen fixtures/settings')
    mapping = {r['id']: r for r in renders(plan)}
    rows = [mapping[ident] for ident in ids]
    if len({r['engine'] for r in rows}) != 1:
        raise ValueError('use one engine per admitted worker chunk')
    ledger = root / 'results.json'
    lock = root / 'chunk.active'
    try:
        lock.touch(exist_ok=False)
    except FileExistsError as exc:
        raise ValueError('another or interrupted chunk owns this directory') from exc
    temp = root / 'results.pending'
    def persist():
        temp.write_bytes(json_bytes(results))
        temp.replace(ledger)
    try:
        results = json.loads(ledger.read_bytes()) if ledger.exists() else {}
        for ident in ids:
            if ident in results or png_path(root, ident).exists():
                raise ValueError(f'already attempted: {ident}')
        if any(event['status'] in ('submitting', 'unknown') for event in results.values()):
            raise ValueError('unresolved prior submission; stop and reconcile the worker')
        for row in rows:
            ref_hashes = {}
            for ref in row['refs']:
                ref_id = f'references/{ref}'
                data = png_path(root, ref_id).read_bytes()
                if sha(data) != results.get(ref_id, {}).get('png_sha256'):
                    raise ValueError(f'unverified reference: {ref_id}')
                ref_hashes[f'nexus-compare-{ref}.png'] = sha(data)
            admit(row['engine'])
            graph = build_graph(row)
            event: dict[str, Any] = dict(status='submitting', graph_sha256=sha(json_bytes(graph)), refs=ref_hashes)
            results[row['id']] = event
            persist()
            start = time.monotonic()
            try:
                data = submit(graph, start + request_seconds)
                if time.monotonic() > start + request_seconds:
                    raise TimeoutError('submission exceeded admitted deadline')
                if png_dims(data) != (row['width'], row['height']):
                    raise ValueError('PNG dimensions do not match the plan')
                with png_path(root, row['id']).open('xb') as output:
                    output.write(data)
                event.update(status='done', png_sha256=sha(data))
            except BaseException as exc:
                event.update(status='unknown', error=type(exc).__name__)
                raise
            finally:
                event['elapsed_seconds'] = round(time.monotonic() - start, 3)
                persist()
    finally:
        lock.unlink()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest='action', required=True)
    plan = subs.add_parser('plan', help='write reproducible offline manifests and grouped review page')
    plan.add_argument('--out', type=Path, required=True, help='new disposable evidence directory')
    plan.add_argument('--comfy', type=Path, required=True, help='ComfyUI source directory, excluded from output')
    plan.add_argument('--seed', type=int, default=43127)
    plan.add_argument('--profile', choices=('smoke', 'review'), default='review')
    plan.add_argument('--challenger', choices=(KLEIN, FLUX3), default=KLEIN)
    plan.add_argument('--first-pair', action='store_true', help='only the no-reference historical scene pair')
    status = subs.add_parser('inventory', help='read only exact local file presence and byte sizes')
    status.add_argument('--models', type=Path, required=True, help='installed ComfyUI model directory')
    args = p.parse_args()
    if args.action == 'inventory':
        print(json.dumps(inventory(args.models), indent=2))
    else:
        out = args.out.resolve()
        if any(p in (out, *out.parents) for p in (args.comfy.resolve().parent, Path(__file__).resolve().parents[2])):
            p.error('use a fresh scratch directory outside ComfyUI and the repo')
        write_plan(out, make_plan(args.seed, args.profile, args.challenger, args.first_pair))
        print(out / 'review.html')


if __name__ == '__main__':
    main()
