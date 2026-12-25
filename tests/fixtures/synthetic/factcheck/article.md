---
title: "An invented study"
---

We ran both protocols on four servers under partial synchrony. Two Tidewheel runs
did not finish.

In most runs, Tidewheel had a lower median latency of 41 ms on four
servers. That covers 38 of 40 runs on four servers.

| Protocol | Median (ms) | Finished runs |
|---|---|---|
| Tidewheel | 41.3 | 38 of 40 |
| Locking | 55.5 | 40 of 40 |
{: data-result-table="tide:latency"}

<figure>
<img src="/images/latency.svg" alt="Latency by protocol">
<figcaption>Median latency on four servers. Tidewheel took 41.25 ms.</figcaption>
</figure>
