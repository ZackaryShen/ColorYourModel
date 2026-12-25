"""Opt-in paired image review. Use cym_choice.py decide for offline replay."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from cym_choice import decide, parse_choices, read_ballots, review_prompt


def _review(provider, model, gateway, prompt, images):
    with tempfile.TemporaryDirectory(prefix='cym-review-') as tmp:
        work = Path(tmp)
        names = []
        for i, raw in enumerate(images):
            name = f'card{i:02}.jpg'
            (work / name).write_bytes(raw)
            names.append(name)
        if provider == 'deepseek':
            args = ['pi', '--offline', '--provider', gateway, '--model', model, '--no-session',
                    '--no-context-files', '--no-tools', '--no-extensions', '--no-mcp', '--no-skills',
                    '--no-prompt-templates', '--thinking', 'off', '--system-prompt',
                    'You are a visual reviewer. Follow the user format.', '-p',
                    *['@' + name for name in names], prompt]
        else:
            choices = dict(type='array', items=dict(type='string', enum=['A', 'B', 'tie']))
            schema = dict(type='object', properties=dict(choices=choices), required=['choices'],
                          additionalProperties=False)
            (work / 'schema.json').write_text(json.dumps(schema), encoding='utf-8')
            args = ['codex', 'exec', '--ignore-user-config', '--skip-git-repo-check', '--ephemeral',
                    '--no-read-memories', '--no-subagents', '--web-search', 'disabled', '-s', 'read-only',
                    '-m', model, '--effort', 'medium', '--json', '-o', 'reply.txt', '--output-schema', 'schema.json']
            for name in names:
                args.extend(['-i', name])
            args.append('-')
        try:
            run = subprocess.run(args, input=prompt.encode() if provider == 'astra' else b'',
                                 cwd=work, capture_output=True, timeout=180)
        except subprocess.TimeoutExpired:
            raise RuntimeError('Review timed out, no automatic retry') from None
        if run.returncode:
            raise RuntimeError(f'Review client exited with code {run.returncode}')
        if provider == 'astra':
            for line in run.stdout.splitlines():
                if line and json.loads(line).get('item', {}).get('type') not in (None, 'agent_message', 'reasoning'):
                    raise ValueError('Unexpected client action during review')
            text = (work / 'reply.txt').read_text(encoding='utf-8')
        else:
            text = run.stdout.decode()
        return json.dumps(dict(choices=parse_choices(text, len(images))))


def run_pair(directory, output, provider, model, gateway):
    if provider not in ('astra', 'deepseek') or (provider == 'deepseek' and not gateway):
        raise ValueError('Select Astra or specify a configured Pi gateway for DeepSeek')
    plan, packets = read_ballots(directory)
    for ballot, (prompt, _) in zip(plan['ballots'], packets):
        names = [plan['items'][row['index']]['target'] for row in ballot['rows']]
        if prompt != review_prompt(names):
            raise ValueError('Expected the standard review prompt')
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    replies = []
    for i, (prompt, images) in enumerate(packets):
        reply = _review(provider, model, gateway, prompt, images)
        (output / f'{i}.json').write_text(reply, encoding='utf-8')
        replies.append(reply)
    result = decide(directory, replies)
    if read_ballots(directory) != (plan, packets):
        raise ValueError('Review inputs changed during inference')
    (output / 'decision.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    return result


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('directory', type=Path)
    cli.add_argument('output', type=Path)
    cli.add_argument('--provider', choices=('astra', 'deepseek'), required=True)
    cli.add_argument('--model', required=True, help='Configured model ID')
    cli.add_argument('--gateway', help='Pi provider name for DeepSeek')
    cli.add_argument('--live', action='store_true', required=True,
                     help='Send both batches of model images and target names. Charges may apply.')
    args = cli.parse_args()
    run_pair(args.directory, args.output, args.provider, args.model, args.gateway)
