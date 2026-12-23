# wic2005_group12

## Team and Parts
- C1 + C4 : Yeaw Jia Ming(23059808)
- C2 (underlay and tenants): kqkq2004 -- Chiong Ke Qian (23004966)
- C3： Lau Jia Xin (23004964)
  

## Monitor the network and demonstrate security

From this directory on a Linux Docker host, run `sudo bash C5/start.sh`. The launcher opens the C4 Mininet console with Prometheus and Grafana. Type `exit` to stop the lab.

- [C5 dashboard, alerts and automatic repair](C5/README.md)
- [C6 security checks](C6/README.md) and [threat model](C6/threat-model.md)
- Run `python3 -B -m unittest -b -v C5.test_monitor C6.test_security` for local tests.
- Run `python3 -B -m docs.make_operations` to refresh the home, C5 and C6 pages after saving evidence.
