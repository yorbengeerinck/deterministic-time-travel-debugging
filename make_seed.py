"""Maakt een cloud-init seed-ISO (label 'cidata') per VM, voor de Ubuntu cloud-OVA.

Gebruik (Windows Python): python make_seed.py <hostnaam> <publieke-sleutel-bestand> <uitvoer.iso>
Vereist: pip install pycdlib
"""
import sys
import pycdlib

host, key_file, out = sys.argv[1], sys.argv[2], sys.argv[3]
hostonly_ip, hostonly_mac = sys.argv[4], sys.argv[5]  # statisch adres op de Host-Only-kaart
pubkey = open(key_file, encoding="utf-8").read().strip()

network_config = f"""version: 2
ethernets:
  nat0:
    match:
      name: enp0s3
    dhcp4: true
  hostonly0:
    match:
      macaddress: "{hostonly_mac}"
    addresses:
      - {hostonly_ip}/24
"""

user_data = f"""#cloud-config
hostname: {host}
users:
  - name: ubuntu
    ssh_authorized_keys:
      - {pubkey}
    sudo: ALL=(ALL) NOPASSWD:ALL
    shell: /bin/bash
ssh_pwauth: false
"""
meta_data = f"instance-id: {host}-net1\nlocal-hostname: {host}\n"

iso = pycdlib.PyCdlib()
iso.new(joliet=3, rock_ridge="1.09", vol_ident="cidata")
import io
# ISO9660-namen zijn max 8 tekens; de lange namen staan in Rock Ridge en Joliet (wat cloud-init leest)
for iso_name, name, content in (("USERDATA", "user-data", user_data), ("METADATA", "meta-data", meta_data),
                                ("NETCONF", "network-config", network_config)):
    data = content.encode("utf-8")
    iso.add_fp(io.BytesIO(data), len(data), f"/{iso_name}.;1",
               rr_name=name, joliet_path=f"/{name}")
iso.write(out)
iso.close()
print(f"seed geschreven: {out}")
