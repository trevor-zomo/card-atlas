<h1 align="center">Automated Grading of Baseball Trading Cards using Convolutional Neural Networks</h1>  

### Authors:  
- Brian Miller (brian.s.miller@du.edu)
- Sean Wendlandt (sean.wendlandt@du.edu)

### Project Overview:
The condition of a trading card significantly influences its worth. However, the current methods to assess a card's condition are insufficient. Non-professionals often lack the accuracy required for card grading, and obtaining professional evaluations is too expensive and time-consuming.

This project aims to automate the card grading process using machine learning. Our neural network utilizes the pretained model ResNet-50 
combined with custom classification and output layers. 

**Data Preprocessing Steps:**
- Web scraping to obtain data
- Manual removal of innacurate data
- Dataset balancing
- Automated removal of PSA label
- Standardize photo dimensions for CNN

### Description of CNN:
![alt text](readme_photos/photo_diagram.png)
- ResNet-50 (pretrained on ImageNet, global average pooled) feeds into dropout and a single softmax prediction layer  
- The diagram shows the original design with three dense layers [1024, 512, 128] in between; they made the model
  memorise the training images, so they are now optional (`--dense_units 1024 512 128`)  
- The training targets spread some weight over the neighbouring grades, so that predicting a PSA 8 for a PSA 9
  counts as less wrong than predicting a PSA 2  

Training is done in two stages:
- Warm-up: 3 epochs, ResNet-50 is frozen and only the prediction layer is trained
- Fine-tuning: up to 15 epochs, ResNet-50 is trained as well, with a low learning rate that decays over the epochs

A tenth of the training images is held out as a validation set, which picks the best epoch and stops the training
early when it no longer improves. The test images are only used for the final evaluation.

### Setup:
The code is one installable Python package, `card_grading` (Python 3.10+):
```
pip install -e ".[all]"
```
Smaller installs are available: `.[train]` (TensorFlow), `.[scrape]`, `.[scan]` (OpenCV, for splitting scans),
`.[notebooks]` and `.[dev]` (tests and linting).

### Usage:
Installing the package adds one command per step of the pipeline:

| Step | Command |
| --- | --- |
| 1. Download PSA's scans and grades of baseball cards | `card-grading-fetch-psa --start_cert 80000000 --count 5000 --output_dir ./final_10k` |
| 2. Crop the PSA label off and standardize the size | `card-grading-crop --parent_dir ./final_10k --output_dir ./final10k_cropped` |
| 3. Add flipped copies of the training images | `card-grading-flip ./data/train` |
| 4. Train and evaluate the model | `card-grading-train --base_path ./data` |

Run any command with `--help` for all of its options. Each training run writes its training log (`log.csv`),
parameters, test results (`metrics.json`) and the best model (`best_model.keras`) to `logs/<timestamp>-<pid>/`.
Progress is saved after every epoch: `card-grading-train --base_path ./data --run_dir logs/<run>` continues a run
that was interrupted.

### Scanning your own cards into a library:
`card-grading-scan` builds a card library: a folder with one image of the front and one of the back of every
card, and a catalogue (`cards.csv`) with one row per card.
```
my_cards/cards.csv
my_cards/images/box01/box01-0001_front.jpg
my_cards/images/box01/box01-0001_back.jpg
my_cards/originals/box01/box01-0001_back.jpg    (only of images that were turned afterwards)
```
It is meant for a sheet-fed duplex scanner such as the Epson FastFoto FF-680W, and works in two ways:
```
# scan the cards in the feeder directly
card-grading-scan --library ./my_cards --batch box01

# or import the folder the scanner's own software saved to
card-grading-scan --library ./my_cards --batch box01 --from_folder ./fastfoto_output
```
- Scanning directly needs SANE's `scanimage` (the `sane-backends` package on Linux and macOS), whose `epsonds`
  driver lists the FF-680W as supported over USB. On Windows, scan with Epson's software and use `--from_folder`.
- Feed the cards sideways (long edge first). Both sides are scanned at 300 dpi and only a card-sized area in the
  middle of the feeder (110 x 100 mm) is read, which takes about half a second per card. 300 dpi is the highest
  resolution at which the FF-680W feeds at its fast speed: `--resolution 600` shows more detail and takes about
  2 seconds per card. `--scan_area WIDTH HEIGHT` changes the area and `--full_area` scans the scanner's whole
  area, which is several times slower. The driver returns blank pages at 240 and 300 dpi when the area is as
  short as 72 mm.
- `--from_folder` understands Epson FastFoto's file names (`name.jpg` for the front, `name_b.jpg` for the back; the
  enhanced `name_a.jpg` copies are ignored) and plain page sequences in which fronts and backs alternate. Turn on
  scanning of the backs in the scanner software.
- Use the same `--batch` name again for the next feeder load of the same box: the numbering continues.
- It does not matter which way round the cards are loaded: `card-grading-identify` (below) turns every image the
  right way up. Until then the fronts are the right way up when the cards were loaded one way and upside down
  when they were loaded the other way (`--flip` swaps the two), and the backs are as they look when the card is
  turned over sideways.
- Every image is cropped to the card and turned upright when the card can be told apart from what is around it.
  Cards where that failed, or whose back is missing, are marked `needs_review` in the catalogue with a note.
- A card that looks like one that is already in the library gets the earlier card's number in the catalogue's
  `same_as` column: it went through the feeder twice, or you have two copies of it. That is told from a fingerprint
  of the picture on the front, whichever way round the card lies, and, once the cards are identified, from their
  codes. Which of the two it is cannot be seen from a scan; you say so in the app (the `duplicate` column: `rescan`
  or `copy`).
- Turning an image saves it again, which costs a little detail each time. The first time an image is turned (by
  `card-grading-identify` or in the app), the scan as it was goes to `originals/`, and that copy is never changed.

Then give every card a code that says what it is:
```
card-grading-identify --library ./my_cards
```
- A vision-language model reads the player, team, position, card number, year and maker off the front and back
  of every card that has not been identified yet. They are added to `cards.csv` together with a code such as
  `1981-FLEER-371-NICOSIA` (year, maker, card number, surname). The card keeps its scan ID (`box01-0001`); two
  copies of the same card get the same code.
- The model runs on a machine of your own behind an OpenAI-compatible server, which `--url` points at (default
  `http://localhost:8001`). With [vLLM](https://docs.vllm.ai) on a machine with a GPU:
  ```
  vllm serve Qwen/Qwen2.5-VL-7B-Instruct --served-model-name card-reader --port 8001 \
      --max-model-len 8192 --limit-mm-per-prompt '{"image": 2}'
  ```
  Qwen2.5-VL-7B read all 24 cards of a test box of 1981 Fleer correctly, at about 1.2 seconds per card on an
  NVIDIA DGX Spark. Qwen3-VL-8B reads as well, but vLLM 0.20 stops with an error when it is sent several cards
  at once.
- Reading a card takes about fifteen questions to the model, most of them to find which way up its two sides
  are: about 8 seconds per card on one server. Name several
  servers to share the work: `--url http://localhost:8001,http://localhost:8002`.
- It does not matter which way round a card was scanned. The model misreads text that is sideways or upside down
  (it takes the batting average for the card number), so it is first shown each side turned different ways and
  asked which is the right way up. The card is read from that one, and both of its images in the library are
  turned the right way up (`--keep_images` leaves them). A back that is printed sideways becomes a landscape image.
- Finding the right way up takes most of the questions. `--back_rotation 270` (or 0, 90, 180) skips it for the
  backs when you know how the backs of a box have to be turned to be read; their images are then left as they are.
- Cards that are worth a closer look raise an alert: every card that matches the library's `watchlist.csv` is
  listed at the end (`ALERT: box01-0007  1981-FLEER-57-RYAN  -  ...`) and marked in the `alert` column. Each line
  of the watchlist is a rule with a `reason`; fill in `year`, `brand` and `card_number` for one particular card,
  or only `player` (a surname is enough) for every card of a player. A library without a watchlist gets a
  starter list of well-known players. It is not a price guide: being on it says nothing about what a card is
  worth. Edit it and run the command again: the cards are not read again, only the alerts are brought up to date.
- The name is read on both sides. A card whose surname differs between front and back, or on which something
  could not be read, gets no code; the `identify_note` column says what needs a look.

Then assess the fronts:
```
card-grading-assess --images ./my_cards/images --pattern "*_front.jpg" --output ./my_cards/assessment.csv
```

### The app:
```
card-grading-app --library ./my_cards
```
opens the card library in the browser (http://localhost:8765), with a button for every step:
- **Scan feeder** scans the cards in the feeder into the batch you name (or imports a folder of scans), and
  measures the centring of the new cards.
- **Identify cards** lets the vision model read the cards, as `card-grading-identify` does.
- **Look up prices** fills in what every identified card sells for ungraded, as a PSA 9 and as a PSA 10, from the
  library's price guide, as `card-grading-prices` does (below). With a grading fee and the least you want to earn filled in, the cards whose
  PSA 10 price clears both are marked "worth grading?" and can be filtered on.
- **Assess cards** measures the centring of every front, finds the cards that are in the library twice (also among
  cards that were scanned before the library kept track of that) and, with a trained model, estimates the grades.
- **Train grade model** trains a model on the cards that you have given a grade of your own (at least 20; a model
  that is any good needs hundreds, spread over the grades). The runs are kept in `<library>/models`, and their
  models can then be chosen under Assess. Training needs the `.[train]` install.

The cards can be searched, filtered (needs a look, not identified, on the watchlist, ...) and sorted. Opening a
card shows both sides, and lets you correct what was read (the code and the watchlist alert follow), turn an image,
and fill in your own grade (keys `1`-`9`, `0` for 10; the arrow keys go to the next card), what the card is worth,
how rare it is and a category of your own. Value and rarity are yours to fill in: the app links to the sold
listings on eBay and PSA's auction prices for the card, but looks no prices up itself. Everything is saved in
`cards.csv`.

A card that looks like an earlier one shows as a possible duplicate until you open it and say which it is; the
"Possible duplicates" filter has buttons that decide all the cards it shows at once, for a stack that went through
the feeder twice. A rescan
is hidden from the library, left out of the counts and the value, and left out of training; another copy stays a
card of its own.

The app has no login and only listens on this computer; `--host 0.0.0.0` opens it to your network.

### What the cards sell for, and which are worth grading:
```
card-grading-prices --library ./my_cards
```
fills in what every identified card sells for ungraded, as a PSA 9 and as a PSA 10, from the library's price guide.
That costs nothing: `my_cards/price_guide.csv` lists the cards of a set that are worth something, with the prices
that you found for them (a "most valuable cards" list of the set, sold listings):
```
year,brand,card_number,player,price_ungraded,price_psa9,price_psa10,source,as_of
1981,FLEER,650,REGGIE JACKSON,2,19,147,oldsportscards.com top 20,2026-11-12
```
A set takes one such list, however many of its cards you have. A card of a set that the guide covers but does not
list is taken to be a common card; the sets that the guide does not cover yet are reported. In the app the three
prices of a card can also be typed into the card itself, and those are kept when the guide is applied again.

The command ends with the cards that are worth sending in: those whose PSA 10 price, less the ungraded price and the
grading fee (`--fee`, default $25), is at least `--min_gain` (default $50). That is what a card earns *if* it comes
back a 10, so look at its centring, corners and surface before paying for it.

### Backing a library up:
```
card-grading-backup --library ./my_cards --to /Volumes/Backup
```
copies the library to `<to>/my_cards`. Only new and changed files are copied, nothing is ever removed from the
backup, and every run keeps the catalogue as it was under a name with the date and time. The app has a button for it.

### Assessing card images:
Two commands turn flatbed scans or photos of loose cards into a spreadsheet:
```
card-grading-split-scan ./scans --output_dir ./cards
card-grading-assess --images ./cards --output assessment.csv --model logs/<run>/best_model.keras
```
- `card-grading-split-scan` cuts every scan in a folder into one straightened, upright image per card, numbered row
  by row. Put the cards on a plain background that contrasts with their edges (black paper behind white-bordered
  cards) and leave a gap between them: cards that touch are left out and reported. Flatbed scans at 300 dpi or
  more work best; photos taken from straight above work too.
- `card-grading-assess` writes one row per card image with its centring (the left/right and top/bottom borders as
  shares, such as `45/55`) and, when a trained model is given with `--model`, the estimated grade, how confident the
  model is, and the probability of every grade. Without `--model` only the centring is measured, which needs no
  TensorFlow.
- The centring is only meaningful for a single card cropped to its edges that has a plain border around its picture.
- A model trained on photos of cards in PSA cases has not seen loose cards, so treat its grades for those as rough
  hints until it has been trained on images like yours.

### Collecting images through the PSA API:
`card-grading-fetch-psa` uses the [PSA Public API](https://www.psacard.com/publicapi) to look cert numbers up and
download PSA's own scans of the baseball cards among them, sorted into `psa1` ... `psa10` folders by grade.
- It needs an API token: sign in at the link above with a PSA account, generate the token on the documentation
  page and put it in the `PSA_API_TOKEN` environment variable.
- A token alone is not enough. PSA only answers accounts it has approved for the API; others get
  "Access to this API is limited to approved customers." Ask PSA for access (`collectors-apis@collectors.com`).
- PSA's standard limit is 100 API calls per day and a card takes up to two calls, so a large dataset needs a higher
  limit as well. The download stops cleanly at the limit; running the same command again continues where it stopped.
- Cards of other categories, half grades and grades with a qualifier (such as OC) are skipped. Every cert number
  that was looked up is listed in `psa_metadata.csv`.
- PSA only has scans for certs of recent years. Use `--certs_file` to look up specific cert numbers instead of a range.
- Check PSA's API agreement before using the images, in particular for training models.

`card-grading-scrape` is the scraper the original dataset was collected with. Collectors.com no longer offers the
search it reads, so it is kept for reference only.

### Training on a public dataset:
The original images are not public, and Collectors.com no longer offers the search they were scraped from.
[PSA-Baseball-Grades](https://github.com/samsilverman/PSA-Baseball-Grades) is a public set of 11,500 slab photos
(1,150 per PSA grade, 150x200 pixels) that the pipeline can be run on:
```
git clone --depth 1 https://github.com/samsilverman/PSA-Baseball-Grades
card-grading-crop --parent_dir PSA-Baseball-Grades --output_dir data --target_width 150
card-grading-train --base_path data --image_height 160 --image_width 160
```
Things to know about that dataset: its repository states no license, its author warns that some grades are wrong
and some images are irrelevant, and it contains exact duplicate images (the train/test split sets those aside in
`data/duplicates/`).

With the commands above, the model reaches the following on the 2,103 test images (guessing at random would get
10% of the exact grades right):

| Exact grade | Within 1 grade | Within 2 grades | Mean grade difference |
| --- | --- | --- | --- |
| 27% | 65% | 82% | 1.5 |

The images are too small to show much of the wear that separates neighbouring grades, and the model is at its
best on the lowest and highest grades.

### Development:
```
ruff check .
pytest
```

### Data:
All 10k cards were downloaded from [Collectors.com](https://www.collectors.com/trading-cards/sport-baseball-cards/20003?lowgrade=1&highgrade=10&gradingservice=2&page=1)

### Description of Files:
```
pyproject.toml            package metadata, dependencies and tool settings
src/card_grading/
    data.py               PSA grades, file naming and the train/test split
    psa_api.py            downloader for PSA's scans and grades (PSA Public API)
    scraping.py           web scraper for Collectors.com (the original data source, no longer online)
    cropping.py           PSA label removal and image resizing
    capture.py            scans cards with a sheet-fed scanner, or imports its scans, into a card library
    scans.py              cuts a scan of several cards into one image per card
    centering.py          measures how well a card's picture is centred between its borders
    assess.py             centring and estimated grade for a folder of card images
    duplicates.py         finds the cards of a library that look like one that is already in it
    prices.py             looks up what the identified cards sell for, ungraded and graded
    backup.py             copies a library to another folder
    app.py                the app: scan, identify, assess, label and train from the browser
    augmentation.py       flipped copies of the training images
    training.py           ResNet-50 model, training and evaluation
scripts/                  shell scripts that run the commands in bulk (dropout sweep, grid search, all grades)
notebooks/                metadata building, dataset balancing and EDA
tests/                    unit tests
testing_data_folder/      a small sample of the dataset, in the layout the training expects
```
