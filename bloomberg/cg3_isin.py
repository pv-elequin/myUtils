import sys
from xbbg import blp
import pandas as pd
import numpy as np

fields1 = ['IDENTIFIER', 'RC', 'MATURITY', 'SECURITY_DES', 'RTG_MOODY', 'RTG_FITCH',
           'RTG_SP', 'RTG_DBRS', 'RTG_KBRA', 'RTG_EGAN_JONES', 'CPN_TYP', 'DEFAULTED',
           '144A_FLAG', 'PRVT_PLACE', 'ISSUER_EQUITY_TICKER', 'ULT_PARENT_TICKER_EXCHANGE',
           'LEGAL_ENTITY_IDENTIFIER', 'SECURITY_TYP', 'SECURITY_TYP2', 'AMT_ISSUED',
           'MTG_ORIG_AMT', 'PAR_AMT', 'CV_COMMON_TICKER', 'CV_SH_PAR', 'CV_CASH_REQUIRED']

fields2 = ['CV_CONV_BY_ISSUER_OR_HOLDER', 'CV_START_DT', 'CV_UNTIL', 'CV_COMMON_EXCH',
           'MARKET_SECTOR_DES', 'MTG_IS_AGENCY_BACKED', 'MARKET_CLASSIFICATION',
           'CNTRY_ISSUE_ISO', 'CRNCY', 'TRADE_CRNCY', 'TICKER_AND_EXCH_CODE', 'IS_CD',
           'ISSUE_DT', 'PUTABLE', 'LETTER_OF_CREDIT_FLAG', 'DIVIDEND_RIGHTS', 'COLLAT_TYP',
           'FUND_ASSET_CLASS_FOCUS', 'EQY_PRIM_EXCH_SHRT', 'IS_SUBORDINATED']

fields3 = ['INFLATION_LINKED_INDICATOR', 'YLD_YTM_BID', 'GOVT_MTY_BNCHMRK_YLD_BID',
           'GOVT_MTY_SPREAD_BID', 'CNTRY_OF_INCORPORATION', 'MTG_SMMEA_STAT', 'BB_COMPOSITE',
           'ID_CUSIP', 'ID_ISIN']

fields = fields1 + fields2 + fields3

isin_diff = ['US62886HBW07']
isin_diff_df = pd.DataFrame(isin_diff, columns=['ISIN'])
isin_diff_df['ISIN'] = isin_diff_df['ISIN'].astype(str).apply(lambda x: '/isin/%s' % x)
queries = list(np.unique(isin_diff_df['ISIN']))
expected_fields1 = {field.lower(): None for field in fields}
print(queries)
print(len(queries))
if len(queries) > 30:
    print("Length of queries too long. Please check. Ice might not have fetched data")
    sys.exit()
result = blp.bdp(queries, flds=fields)
result.to_csv(f"bbg_data_11.20.csv", index=False)