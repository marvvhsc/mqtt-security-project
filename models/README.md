# Saved detector models

`full/` contains the full-input models trained on the prepared dataset from
commit `3a11c58`. The two model files total about 11.7 MB.

- `device/models.pkl`: Isolation Forest, LOF and One-Class SVM for each of the
  four device accounts.
- `broker/models.pkl`: the same three model types for the whole broker.
- Each `calibration.json`: input order, rule limits and model alert cutoffs.
  `zero` accepts every normal validation row; `small` allows up to 0.1% alerts
  per profile. Both use the same fitted models.
- `experiment-plan.json`: the original experiment's settings, package versions
  and source hashes. It records both full and traffic input configurations.

Use the recorded Python and package versions when loading these pickle files.
Only load pickle files from a trusted source.

See the [results](../docs/detector-results.md) for measured accuracy and limitations.
These are offline prototypes. Saving them does not enable live blocking.

To train another set, follow the [training guide](../docs/detector-prototype.md).
Keep new experiment output in `.local/` until it is ready to share.
