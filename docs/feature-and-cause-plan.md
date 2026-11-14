# Explain why an alert happened

Alerts should explain the observed behavior behind a decision.
For example: "The temperature sensor sent 20 messages in five seconds."

The detector produces scores and alert decisions. Cause tags and explanations
are not implemented yet.

## Available measurements

Each row covers five seconds. These measurements can support explanations:

| CSV column | Plain meaning |
|---|---|
| `publish_count`, `publish_rate` | How many messages arrived, and how fast |
| `publish_peak_1s` | Most messages in one logged second |
| `publish_denied_count` | How many publishing attempts the broker blocked |
| `unexpected_topic_count` | How many different topics were outside the device's allowed list |
| `connect_count`, `disconnect_count` | How many times the device connected or disconnected |
| `payload_size_mean` | Average message size in bytes |
| `connection_rejected_count` | Connection rejections recorded by the broker collector |

A quiet device can be normal. A reconnect can be normal too.
Message size gives the number of bytes, not the temperature or other value
inside the message. A missing measurement means unknown, not zero.

`new_topic_count` means topics absent from normal training.
`unexpected_topic_count` means topics outside the configured permission list.
Use the latter for the current forbidden-topic checks.

See the [training guide](detector-prototype.md) for which inputs each model uses.

## Start with two explanations

| Suggested tag | Evidence to report | Example |
|---|---|---|
| `high_publish_rate` | Message rate and the normal limit | 20 messages in five seconds; normal maximum was 2 |
| `topic_violation` | Denied publishes and unexpected topics | 4 denied publishes on 1 unexpected topic |

These describe observed behavior. High traffic alone does not prove denial of
service, and a topic violation does not prove a device was hacked.

The labelled attacks cover only temperature flooding and forbidden-topic
attempts. Attacks on other devices have not been tested.

## Next steps

1. Give every alert its time, device or broker name, score, cutoff and explanation.
2. Add the two cause checks above. A known topic violation should raise an alert
   even when the model misses it. Report `unknown` when the cause is unclear;
   allow multiple tags when the evidence supports them.
3. Measure attack detection and explanation accuracy separately. Also check
   whether normal traffic gets wrongly accused.
4. Test the chosen setup on fresh recordings.
5. Connect alerts to the account controller, then test blocking and recovery.
   A broker-wide alert needs device evidence before choosing an account to block.

Use measured traffic to explain alerts. Do not read the dataset's `label` or
`scenario_type` to produce the answer.

## What needs more data or code?

- Brute-force login attacks need reliable failed-login counts and source details.
- Malformed packets need protocol-error records.
- SlowITe needs information about open connections, their age and activity.
- Odd sensor values need the actual message contents.
- Automatic response needs trust scoring, rate limiting and recovery.
- Tests against a reference dataset, response-time measurements and resource-use
  measurements are pending.

See the [results](detector-results.md) for offline detection measurements.
