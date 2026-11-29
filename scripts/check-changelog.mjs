#!/usr/bin/env node
// Refuse to publish a version that the changelog does not describe.
//
// Runs from `prepublishOnly`, so npm calls it right before uploading. The check
// is deliberately dumb: the first version heading in CHANGELOG.md must be the
// version in package.json. If they disagree, the publish is a mistake — either
// the version was bumped without a note, or the note was written for a version
// that never got bumped.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const pkg = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'));
const changelog = readFileSync(join(root, 'CHANGELOG.md'), 'utf8');

const heading = /^##\s+(\d+\.\d+\.\d+)\b.*$/m.exec(changelog);
if (!heading) {
  console.error('CHANGELOG.md has no "## x.y.z" heading; add one for ' + pkg.version);
  process.exit(1);
}

const documented = heading[1];
if (documented !== pkg.version) {
  console.error(
    `package.json is ${pkg.version} but the newest CHANGELOG entry is ${documented}.\n` +
    `Write the entry for ${pkg.version} first (or bump the version), then publish.`,
  );
  process.exit(1);
}

console.log(`changelog entry for ${pkg.version} is present`);
