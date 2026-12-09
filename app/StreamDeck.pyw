# Dubbelklik dit bestand op Windows: start de StreamDeck-app zonder zwart
# consolevenster (.pyw opent met pythonw). Op macOS/Linux werkt het ook,
# maar daar kun je net zo goed streamdeck_app.py starten.
import os
import runpy

runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "streamdeck_app.py"),
               run_name="__main__")
