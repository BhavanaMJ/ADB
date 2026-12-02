# Dataset Card Generator

`DatasetCardGenerator` (`backend/app/exporting/dataset_card_generator.py`) deterministically generates `workflows/{workflow_id}/07_packaging/v{N}/README.md` from verified project, schema, provenance, validation, deduplication, and benchmark metadata.

## Required Sections

Includes all 23 sections: title, short description, purpose, intended use, out-of-scope uses, structure, schema & fields, record count, version, creation date, generation methodology, synthetic/sourced/transformed breakdown, collection sources, provenance, license information, known limitations, bias & quality considerations, validation results, deduplication summary, benchmark summary, split configuration, citation information, and contact/maintainer information.

## Accuracy & Safety Rules

- Unknown sources, citations, or maintainers render as `Not provided`.
- Unverified licenses render as `Unverified / Not provided (commercial_ready=false)`.
- Synthetic records are explicitly distinguished from sourced records and never claimed as factual ground truth.

