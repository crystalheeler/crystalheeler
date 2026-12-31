"""The Python files that make up the AnyCam add-on, entry point first.

The release gate, the tests and the packager read this list. The gate
also checks it against the imports and against the Dockerfile.
"""
MODULES = ["camera_discovery.py", "camera_db.py", "page_script.py",
           "anycam_brand.py", "anycam_credentials.py", "anycam_focus.py",
           "anycam_go2rtc.py", "anycam_host.py", "anycam_motion.py",
           "anycam_page.py", "anycam_probe.py", "anycam_scan.py",
           "anycam_snap.py", "anycam_storage.py", "anycam_mjpeg.py",
           "anycam_zones.py", "anycam_upload.py", "anycam_gate.py",
           "anycam_backup.py", "anycam_objects.py", "anycam_net.py",
           "anycam_disk.py", "anycam_ha.py", "anycam_feed.py", "anycam_ai.py",
           "anycam_ai_setup.py", "anycam_ai_worker.py", "anycam_tracker.py",
           "anycam_ai_alerts.py", "anycam_boxes.py", "anycam_ignore.py",
           "anycam_link.py", "anycam_ptz.py"]
