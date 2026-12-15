from pathlib import Path
from googleapiclient.discovery import build
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

# If modifying these scopes, delete the file token.pickle.
apis_url = 'https://www.googleapis.com/auth'
scopes = [f'{apis_url}/spreadsheets', f"{apis_url}/calendar", f"{apis_url}/gmail.readonly"]

creds = None
# The file token.json stores the user's access and refresh tokens, and is
# created automatically when the authorization flow completes for the first time.
script_dir = Path(__file__).resolve().parent
token_file = script_dir / 'google-api-token.json'
creds_file = script_dir / 'google-api-credentials.json'
if token_file.exists():
    creds = Credentials.from_authorized_user_file(str(token_file), scopes)
# If there are no (valid) credentials available, let the user log in.
if not creds or not creds.valid:
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        creds = InstalledAppFlow.from_client_secrets_file(str(creds_file), scopes).run_local_server(port=0)
    # Save the credentials for the next run
    token_file.write_text(creds.to_json())

# Call the Sheets API
spreadsheets = build('sheets', 'v4', credentials=creds).spreadsheets()
sheets = spreadsheets.values()

# Call the Calendar API
calendar = build('calendar', 'v3', credentials=creds)


def get_grid_id(sheet_id: str, sheet_name: str) -> str:
    """Return a grid id for the given sheet name."""
    sheet = spreadsheets.get(spreadsheetId=sheet_id).execute()
    return next(grid['properties']['sheetId']
                for grid in sheet['sheets']
                if grid['properties']['title'] == sheet_name)


def get_data(sheet_id: str, sheet_name: str, data_range: str) -> list[list[str]]:
    """Fetch a range of data from a specified workbook and worksheet."""
    return sheets.get(spreadsheetId=sheet_id, range=f'{sheet_name}!{data_range}').execute()['values']


def update_cell(sheet_id: str, sheet_name: str, cell: str, value):
    """Update a cell in a specified sheet with the given value."""
    range_spec = f'{sheet_name}!{cell}' if sheet_name else cell
    payload = {'values': [[value]], 'majorDimension': "ROWS", 'range': range_spec}
    sheets.update(spreadsheetId=sheet_id, range=range_spec,
                  valueInputOption='USER_ENTERED', body=payload).execute(num_retries=5)


def update_note(workbook_id, grid_id: str, row: int, col: int, note_text: str):
    """Update a cell note. Set note_text to a blank string to clear the note. Row and column are zero-based."""
    request = {
        'updateCells': {
            'range': {
                'sheetId': grid_id,
                'startRowIndex': row,
                'endRowIndex': row + 1,
                'startColumnIndex': col,
                'endColumnIndex': col + 1
            },
            'rows': [{
                'values': [{
                    'note': note_text
                }]
            }],
            'fields': 'note'
        }
    }
    spreadsheets.batchUpdate(
        spreadsheetId=workbook_id,
        body={'requests': [request]}
    ).execute(num_retries=5)


def update_cells(workbook_id, sheet_name, cell_range, values):
    """Update a cell range in a specified sheet with the given values."""
    cells = {'range': f'{sheet_name}!{cell_range}' if sheet_name else cell_range, 'values': values}
    sheets.batchUpdate(spreadsheetId=workbook_id,
                       body={'value_input_option': 'USER_ENTERED', 'data': cells}).execute(num_retries=5)


def fill_down(sheet_id: str, grid_id: str, start_column: int, column_count: int, from_row: int, fill_row_count: int):
    """Fill a range down from a starting row. Rows and columns are zero-based."""
    request_body = {
        'requests': [{'autoFill': {
            'useAlternateSeries': False,
            'sourceAndDestination': {
                'source': {
                    'sheetId': grid_id,
                    'startRowIndex': from_row,
                    'endRowIndex': from_row + 1,  # half-open
                    'startColumnIndex': start_column,
                    'endColumnIndex': start_column + column_count - 1,
                },
                'dimension': 'ROWS',
                'fillLength': fill_row_count
            }
        }}]
    }
    spreadsheets.batchUpdate(spreadsheetId=sheet_id, body=request_body).execute(num_retries=5)


def get_column(col):
    """Return a column label A-Z for i in the range 1-26, or AA-ZZ for i in the range 27-702."""
    # https://stackoverflow.com/questions/19153462/get-excel-style-column-names-from-column-number
    column_name = ''
    div = col
    while div:
        div, mod = divmod(div - 1, 26)  # will return (x, 0 .. 25)
        column_name = chr(mod + 65) + column_name
    return column_name


def get_range_spec(first_col, first_row, last_col, last_row):
    """Return a range spec like A1:E5. Rows and columns are 1-based."""
    return f'{get_column(first_col)}{first_row}:{get_column(last_col)}{last_row}'
