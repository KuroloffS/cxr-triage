#!/usr/bin/env python3
"""Keep asking Oracle Cloud for an Always Free Ampere VM until one is free.

Free ARM capacity often runs out ("Out of host capacity"), and the console
only lets you retry by hand. This script retries the launch on a timer, stops
at the first success and prints the VM's public IP.

It never creates a second VM: before every round it looks for a live instance
with the same name and, if there is one, reports it and exits.

Needs the OCI Python SDK (``pip install oci``) and an API key in
``~/.oci/config``; see https://docs.oracle.com/iaas/Content/API/Concepts/sdkconfig.htm

Example (one launch request per round; the sizes take turns, largest first)::

    python deploy/oci_launch_retry.py \\
        --subnet-name "public subnet-cxr-triage-vcn" \\
        --ssh-key ~/.ssh/id_ed25519.pub --shapes 2:12,1:6

Run with ``--check`` first: it resolves the image, subnet and availability
domains and exits without launching anything.

Exit codes: 0 = VM exists, 1 = gave up (``--max-hours``), 2 = error that a
retry won't fix (bad config, auth, quota).
"""

from __future__ import annotations

import argparse
import datetime as dt
import random
import sys
import time
from pathlib import Path

import oci

SHAPE = "VM.Standard.A1.Flex"
LIVE_STATES = {"PROVISIONING", "STARTING", "RUNNING", "STOPPING", "STOPPED", "MOVING"}


def log(msg: str) -> None:
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}", flush=True)


def die(msg: str) -> None:
    log(msg)
    raise SystemExit(2)


def parse_shapes(text: str) -> list[tuple[float, float]]:
    shapes = []
    for part in text.split(","):
        ocpus, mem = part.split(":")
        shapes.append((float(ocpus), float(mem)))
    return shapes


def find_image(compute, compartment: str, os_name: str, os_version: str) -> oci.core.models.Image:
    images = compute.list_images(
        compartment,
        operating_system=os_name,
        operating_system_version=os_version,
        shape=SHAPE,
        lifecycle_state="AVAILABLE",
        sort_by="TIMECREATED",
        sort_order="DESC",
    ).data
    if not images:
        die(f"No '{os_name} {os_version}' image for {SHAPE} in this region.")
    return images[0]


def find_subnet(network, compartment: str, name: str) -> oci.core.models.Subnet:
    subnets = network.list_subnets(compartment, display_name=name, lifecycle_state="AVAILABLE").data
    if not subnets:
        die(f"No subnet named '{name}' in the compartment.")
    if subnets[0].prohibit_public_ip_on_vnic:
        die(f"Subnet '{name}' is private; the VM needs a public subnet.")
    return subnets[0]


def find_live_instance(compute, compartment: str, name: str):
    for inst in compute.list_instances(compartment, display_name=name).data:
        if inst.lifecycle_state in LIVE_STATES:
            return inst
    return None


def public_ip(compute, network, compartment: str, instance_id: str) -> str | None:
    for att in compute.list_vnic_attachments(compartment, instance_id=instance_id).data:
        if att.lifecycle_state == "ATTACHED":
            ip = network.get_vnic(att.vnic_id).data.public_ip
            if ip:
                return ip
    return None


def report(compute, network, compartment: str, inst) -> None:
    if inst.lifecycle_state != "RUNNING":
        log(f"Waiting for {inst.display_name} to reach RUNNING (now {inst.lifecycle_state}) ...")
        inst = oci.wait_until(
            compute, compute.get_instance(inst.id), "lifecycle_state", "RUNNING", max_wait_seconds=900
        ).data
    ip = public_ip(compute, network, compartment, inst.id)
    shape = inst.shape_config
    log(f"VM ready: {inst.display_name}  {shape.ocpus:g} OCPU / {shape.memory_in_gbs:g} GB")
    log(f"OCID: {inst.id}")
    print(f"PUBLIC_IP={ip}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="~/.oci/config")
    ap.add_argument("--profile", default="DEFAULT")
    ap.add_argument("--name", default="cxr-triage", help="instance display name")
    ap.add_argument("--compartment", help="compartment OCID (default: the tenancy root)")
    sub = ap.add_mutually_exclusive_group(required=True)
    sub.add_argument("--subnet-id")
    sub.add_argument("--subnet-name")
    ap.add_argument("--ssh-key", required=True, help="path to an SSH public key")
    ap.add_argument("--shapes", default="2:12,1:6", help="OCPU:GB sizes that take turns (default 2:12,1:6)")
    ap.add_argument("--image-os", default="Canonical Ubuntu")
    ap.add_argument("--image-version", default="24.04")
    ap.add_argument("--boot-gb", type=int, help="boot volume size (default: the image's)")
    ap.add_argument("--interval", type=int, default=120, help="seconds between rounds (default 120)")
    ap.add_argument("--max-hours", type=float, default=0, help="give up after this long (0 = never)")
    ap.add_argument("--check", action="store_true", help="resolve everything, launch nothing")
    args = ap.parse_args()

    config = oci.config.from_file(str(Path(args.config).expanduser()), args.profile)
    oci.config.validate_config(config)
    compartment = args.compartment or config["tenancy"]
    compute = oci.core.ComputeClient(config)
    network = oci.core.VirtualNetworkClient(config)
    identity = oci.identity.IdentityClient(config)

    ssh_key = Path(args.ssh_key).expanduser().read_text(encoding="utf-8").strip()
    shapes = parse_shapes(args.shapes)
    ads = [ad.name for ad in identity.list_availability_domains(compartment).data]
    image = find_image(compute, compartment, args.image_os, args.image_version)
    if args.subnet_id:
        subnet = network.get_subnet(args.subnet_id).data
    else:
        subnet = find_subnet(network, compartment, args.subnet_name)

    log(f"Region {config['region']}, availability domains: {', '.join(ads)}")
    log(f"Image {image.display_name}")
    log(f"Subnet {subnet.display_name} ({subnet.cidr_block})")
    log(f"Sizes to try: {', '.join(f'{o:g} OCPU / {m:g} GB' for o, m in shapes)}")

    existing = find_live_instance(compute, compartment, args.name)
    if existing:
        log(f"An instance named '{args.name}' already exists ({existing.lifecycle_state}).")
        if args.check:
            return 0
        report(compute, network, compartment, existing)
        return 0
    if args.check:
        log("Check passed; nothing launched.")
        return 0

    # One launch request per round: Oracle throttles (429) launches sent less
    # than a couple of minutes apart, so sizes and ADs take turns across rounds.
    deadline = time.monotonic() + args.max_hours * 3600 if args.max_hours else None
    attempt = 0
    while True:
        attempt += 1
        throttled = False
        combos = [(ad, shape) for shape in shapes for ad in ads]
        ad, (ocpus, mem) = combos[(attempt - 1) % len(combos)]
        where = f"#{attempt} {ad.split(':')[-1]} {ocpus:g}/{mem:g}"
        details = oci.core.models.LaunchInstanceDetails(
            availability_domain=ad,
            compartment_id=compartment,
            display_name=args.name,
            shape=SHAPE,
            shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=ocpus, memory_in_gbs=mem),
            source_details=oci.core.models.InstanceSourceViaImageDetails(
                source_type="image", image_id=image.id, boot_volume_size_in_gbs=args.boot_gb
            ),
            create_vnic_details=oci.core.models.CreateVnicDetails(
                subnet_id=subnet.id, assign_public_ip=True, display_name=args.name
            ),
            metadata={"ssh_authorized_keys": ssh_key},
        )
        try:
            inst = compute.launch_instance(details, retry_strategy=oci.retry.NoneRetryStrategy()).data
        except oci.exceptions.ServiceError as e:
            msg = (e.message or "").strip()
            if e.status == 429:
                log(f"{where}: throttled by Oracle; backing off")
                throttled = True
            elif e.status >= 500:
                log(f"{where}: " + ("out of capacity" if "capacity" in msg.lower() else f"{e.status} {e.code}: {msg}"))
            elif e.code == "LimitExceeded" and len(shapes) > 1:
                log(f"{where}: over the account limit, dropping this size: {msg}")
                shapes.remove((ocpus, mem))
            else:
                die(f"{where}: {e.status} {e.code}: {msg}")
        except (oci.exceptions.RequestException, oci.exceptions.ConnectTimeout, OSError) as e:
            # Network trouble. If the launch did go through, the check after the sleep finds it.
            log(f"{where}: {type(e).__name__}: {e}")
        else:
            log(f"#{attempt} launched {ocpus:g} OCPU / {mem:g} GB in {ad}")
            report(compute, network, compartment, inst)
            return 0

        if deadline and time.monotonic() > deadline:
            log(f"Gave up after {args.max_hours:g} h.")
            return 1
        wait = args.interval * (3 if throttled else 1) + random.randint(0, 30)
        time.sleep(wait)
        # Someone may have created it by hand in the meantime.
        try:
            existing = find_live_instance(compute, compartment, args.name)
        except (oci.exceptions.ServiceError, oci.exceptions.RequestException, oci.exceptions.ConnectTimeout, OSError) as e:
            log(f"Couldn't list instances ({type(e).__name__}); retrying next round")
            continue
        if existing:
            log(f"'{args.name}' now exists ({existing.lifecycle_state}); stopping.")
            report(compute, network, compartment, existing)
            return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("Stopped.")
        sys.exit(130)
    except oci.exceptions.ServiceError as e:  # setup calls: auth, wrong OCIDs, missing policy
        log(f"Oracle API error: {e.status} {e.code}: {e.message}")
        sys.exit(2)
