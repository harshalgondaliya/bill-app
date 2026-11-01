import subprocess
import os
from pathlib import Path


def _powershell_escape(value: str) -> str:
    return value.replace("'", "''")


def put_file_on_windows_clipboard(file_path: str) -> None:
    """
    Put the PDF on the Windows clipboard as a file.

    After this, the user can:
        1. Select a WhatsApp chat
        2. Press Ctrl + V
        3. WhatsApp will attach the PDF
    """

    path = str(Path(file_path).resolve())

    if not Path(path).exists():
        raise FileNotFoundError(f"PDF not found: {path}")

    escaped = _powershell_escape(path)

    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$files = New-Object System.Collections.Specialized.StringCollection; "
        f"$files.Add('{escaped}'); "
        "[System.Windows.Forms.Clipboard]::SetFileDropList($files)"
    )

    subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-STA",
            "-Command",
            script,
        ],
        check=True,
        creationflags=getattr(
            subprocess,
            "CREATE_NO_WINDOW",
            0,
        ),
    )


def open_whatsapp() -> None:
    """Open WhatsApp Desktop without an artificial delay."""
    try:
        # os.startfile uses the Windows shell directly and avoids
        # starting an extra cmd.exe process.
        os.startfile("whatsapp:")
    except OSError:
        # Fallback for systems where the protocol launch fails.
        subprocess.Popen(
            ["cmd", "/c", "start", "", "whatsapp:"],
            shell=False,
        )


def prepare_pdf_for_whatsapp(pdf_path: str) -> None:
    """
    Put an already-generated PDF on the Windows clipboard and open
    WhatsApp Desktop.

    This function does NOT generate the PDF.
    """

    path = Path(pdf_path).resolve()

    if not path.exists():
        raise FileNotFoundError(
            f"Temporary PDF not found: {path}"
        )

    # Start WhatsApp first. Windows launches it asynchronously, so its
    # startup overlaps the clipboard operation instead of happening after it.
    open_whatsapp()

    # Put the already-generated PDF on the clipboard immediately.
    put_file_on_windows_clipboard(str(path))

    print()
    print("WhatsApp Desktop opened.")
    print("Select the desired chat.")
    print("Press Ctrl+V to attach the PDF.")
    print()


def cleanup_temp_file(pdf_path: str) -> None:
    """
    Delete the temporary PDF.
    """

    try:
        path = Path(pdf_path)

        if path.exists():
            path.unlink()

        # Remove the bill-specific temporary folder if it is now empty.
        parent = path.parent
        if parent != parent.parent and parent.name.startswith("bill_"):
            try:
                parent.rmdir()
            except OSError:
                pass

    except OSError as error:
        print(
            f"Could not delete temporary PDF: {error}"
        )
