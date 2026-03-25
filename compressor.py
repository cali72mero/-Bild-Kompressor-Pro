import sys
import os
import time
import psutil
from concurrent.futures import ProcessPoolExecutor, as_completed
from webdav3.client import Client as WebdavClient
from getpass import getpass
from PIL import Image

# Default hardware configs based on current system
CONFIG = {
    'cpu_cores': psutil.cpu_count(logical=True) or 1,
    'ram_gb': psutil.virtual_memory().total / (1024**3),
    'ssd_gb': psutil.disk_usage('/').total / (1024**3),
}

# WebDAV configuration
WEBDAV_OPTIONS = {
    'webdav_hostname': '',
    'webdav_login': '',
    'webdav_password': ''
}

LOCAL_DIR = 'downloaded_images'
COMPRESSED_DIR = 'compressed_images'

def get_max_storage_bytes():
    return min(1.6 * 1024 * 1024 * 1024, CONFIG['ssd_gb'] * 1024 * 1024 * 1024 * 0.1)

def get_min_free_ram_mb():
    return 100

def setup_webdav():
    print("\n--- WebDAV Setup ---")
    WEBDAV_OPTIONS['webdav_hostname'] = input("Enter WebDAV Hostname (URL): ").strip()
    WEBDAV_OPTIONS['webdav_login'] = input("Enter WebDAV Username: ").strip()
    WEBDAV_OPTIONS['webdav_password'] = getpass("Enter WebDAV Password: ").strip()

def get_webdav_client():
    return WebdavClient(WEBDAV_OPTIONS)

def get_local_storage_size(directory):
    total_size = 0
    if not os.path.exists(directory):
        return 0
    for dirpath, _, filenames in os.walk(directory):
        for f in filenames:
            fp = os.path.join(dirpath, f)
            if not os.path.islink(fp):
                total_size += os.path.getsize(fp)
    return total_size

def check_memory():
    """Check if free memory is above the threshold. If not, pause."""
    min_ram = get_min_free_ram_mb()
    free_ram_mb = psutil.virtual_memory().available / (1024 * 1024)
    while free_ram_mb < min_ram:
        print(f"Warning: Low memory ({free_ram_mb:.2f} MB free). Pausing for 30 seconds to prevent crash...")
        time.sleep(30)
        free_ram_mb = psutil.virtual_memory().available / (1024 * 1024)

def compress_image(local_file_path, compressed_file_path):
    # This runs in subprocess, can also check memory
    try:
        with Image.open(local_file_path) as img:
            rgb_im = img.convert('RGB')
            rgb_im.save(compressed_file_path, "JPEG", optimize=True, quality=85)
        return True
    except Exception as e:
        print(f"Error compressing {local_file_path}: {e}")
        return False

def process_webdav_directory(client, remote_path):
    print(f"\nScanning remote directory: {remote_path}")
    try:
        files = client.list(remote_path)
    except Exception as e:
        print(f"Error listing directory {remote_path}: {e}")
        return False

    os.makedirs(LOCAL_DIR, exist_ok=True)
    os.makedirs(COMPRESSED_DIR, exist_ok=True)

    downloaded_files = []
    max_bytes = get_max_storage_bytes()

    # Phase 1: Download files up to MAX limit
    for file_info in files:
        if file_info == '' or file_info == '/' or file_info.endswith('/'):
            continue

        # Check if already processed (has _compressed suffix)
        if '_compressed.jpg' in file_info:
            continue

        ext = os.path.splitext(file_info)[1].lower()
        if ext not in ['.jpg', '.jpeg', '.png', '.bmp', '.gif']:
            continue

        remote_file_path = os.path.join(remote_path, file_info).replace('\\', '/')
        local_file_path = os.path.join(LOCAL_DIR, file_info)

        current_size = get_local_storage_size(LOCAL_DIR)

        if current_size >= max_bytes:
            print(f"Storage limit reached ({current_size / (1024**3):.2f} GB / {max_bytes / (1024**3):.2f} GB). Stopping download for this batch.")
            break

        # Check memory before downloading
        check_memory()

        print(f"Downloading {remote_file_path}...")
        try:
            client.download_sync(remote_path=remote_file_path, local_path=local_file_path)
            downloaded_files.append((local_file_path, file_info))
        except Exception as e:
            print(f"Error downloading {remote_file_path}: {e}")

    # Phase 2: Compress and upload using multiprocessing based on CPU cores
    if not downloaded_files:
        print("No more files to process in this directory.")
        return False

    print(f"\nProcessing {len(downloaded_files)} files using {CONFIG['cpu_cores']} CPU cores...")

    # Check memory before starting intense compression
    check_memory()

    with ProcessPoolExecutor(max_workers=CONFIG['cpu_cores']) as executor:
        futures = []
        for local_file_path, file_info in downloaded_files:
            filename, _ = os.path.splitext(file_info)
            new_file_info = f"{filename}_compressed.jpg"
            compressed_file_path = os.path.join(COMPRESSED_DIR, new_file_info)
            futures.append(executor.submit(compress_image, local_file_path, compressed_file_path))

        # Wait for compression
        for future in as_completed(futures):
            future.result()

    # Upload and cleanup sequentially
    print("\nUploading compressed files and cleaning up...")
    for local_file_path, file_info in downloaded_files:
        # Check memory before upload step
        check_memory()

        filename, _ = os.path.splitext(file_info)
        new_file_info = f"{filename}_compressed.jpg"

        compressed_file_path = os.path.join(COMPRESSED_DIR, new_file_info)

        remote_file_path_old = os.path.join(remote_path, file_info).replace('\\', '/')
        remote_file_path_new = os.path.join(remote_path, new_file_info).replace('\\', '/')

        if os.path.exists(compressed_file_path):
            print(f"Uploading {new_file_info} to {remote_file_path_new}...")
            try:
                # Upload the new compressed version
                client.upload_sync(remote_path=remote_file_path_new, local_path=compressed_file_path)

                # Delete the old uncompressed version on the cloud
                try:
                    print(f"Deleting original {remote_file_path_old} from cloud...")
                    client.clean(remote_file_path_old)
                except Exception as e:
                    print(f"Could not delete original file on cloud {file_info}: {e}")

            except Exception as e:
                print(f"Error uploading {file_info}: {e}")
            finally:
                # Local cleanup (whether upload succeeds or fails)
                try:
                    os.remove(local_file_path)
                    os.remove(compressed_file_path)
                except Exception as e:
                    print(f"Error cleaning up local files for {file_info}: {e}")

    return True # Indicates that we processed a batch

def input_hardware_config():
    print("\n--- Hardware Configuration ---")
    try:
        cores = input(f"Enter number of CPU cores [Current: {CONFIG['cpu_cores']}]: ")
        if cores.strip():
            CONFIG['cpu_cores'] = int(cores)

        ram = input(f"Enter RAM in GB [Current: {CONFIG['ram_gb']:.2f}]: ")
        if ram.strip():
            CONFIG['ram_gb'] = float(ram)

        ssd = input(f"Enter SSD Storage in GB [Current: {CONFIG['ssd_gb']:.2f}]: ")
        if ssd.strip():
            CONFIG['ssd_gb'] = float(ssd)

        print("Configuration updated successfully.")
    except ValueError:
        print("Invalid input. Please enter numeric values.")

def start_process():
    if not WEBDAV_OPTIONS['webdav_hostname']:
        setup_webdav()

    client = get_webdav_client()
    try:
        client.check('webdav_hostname')
    except Exception as e:
        print(f"Could not connect to WebDAV: {e}")
        return

    remote_dir = input("\nEnter remote WebDAV directory to process (e.g., '/images/'): ").strip()
    if not remote_dir:
        remote_dir = '/'

    # Continuously run to process batches if necessary
    print("\nStarting continuous batch processing...")
    while True:
        check_memory()
        processed_any = process_webdav_directory(client, remote_dir)

        if not processed_any:
            # Clean break if no files were processed
            break

    print("\nAll batches processed successfully.")

def main_menu():
    while True:
        print("\n--- Main Menu ---")
        print("1. Start")
        print("2. Enter Hardware Specs")
        print("3. Exit")

        choice = input("Select an option: ")

        if choice == '1':
            start_process()
            break
        elif choice == '2':
            input_hardware_config()
        elif choice == '3':
            print("Exiting...")
            sys.exit(0)
        else:
            print("Invalid choice. Please enter 1, 2, or 3.")

if __name__ == "__main__":
    main_menu()
