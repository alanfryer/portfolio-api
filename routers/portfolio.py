import logging
from fastapi import APIRouter, status, Depends, HTTPException
from schemas import Portfolio, Portfolios, Stock, StockBase, StockUpdateInput, StockResponse, StocksResponse
from typing import Dict
from services.authorization_service import authenticate
from services.authorization_service import authorize
from services.database_service import DatabaseService
from services.portfolio_service import PortfolioService

logger = logging.getLogger("portfolio_app")
router = APIRouter(prefix="/v1/portfolios", tags=["Portfolio Management"])

def get_db_service() -> DatabaseService:
    return DatabaseService()

def get_portfolio_service(
    db_service: DatabaseService = Depends(get_db_service),
) -> PortfolioService:
    return PortfolioService(db_service)


# --- LIVE PERFORMANCE ROUTES ---
@router.get("/", response_model=Portfolios, response_model_exclude_unset=True, status_code=status.HTTP_200_OK)
def get_portfolios(
    db: DatabaseService = Depends(get_db_service),
    authenticated: dict = Depends(authorize),
):
    return db.get_portfolios()

@router.get("/{portfolio_id}", response_model=Portfolio, response_model_exclude_unset=True, status_code=status.HTTP_200_OK)
def get_portfolio(
    portfolio_id: str,
    db: DatabaseService = Depends(get_db_service),
    authenticated: dict = Depends(authorize),
):
    return db.get_portfolio(portfolio_id)

@router.post("/", response_model=Portfolio, status_code=status.HTTP_201_CREATED)
def add_portfolio(
    portfolio: Portfolio,
    db: DatabaseService = Depends(get_db_service),
    authenticated: dict = Depends(authorize),
   
):
    portfolio_id = portfolio.id

    existing_portfolio = db.get_portfolio(portfolio_id)

    if existing_portfolio:
        # Fixed Status Code: 409 Conflict accurately represents resource duplication collisions
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Portfolio '{portfolio_id}' already exists. Use PUT to modify it."
        )

    db.add_portfolio(portfolio)
    return portfolio

@router.delete("/{portfolio_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_portfolio(
    portfolio_id: str,
    db: DatabaseService = Depends(get_db_service),
    authenticated: dict = Depends(authenticate),  
):
    portfolio = db.get_portfolio(portfolio_id)

    if not portfolio:        
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"The Portfolio '{portfolio_id}' does not exist'."
        )

    db.delete_portfolio(portfolio_id)
    logger.info(f"Successfully deleted Portfolio '{portfolio_id}'.")
    return None

@router.get("/{portfolio_id}/stocks", response_model=StocksResponse | list[Stock], status_code=status.HTTP_200_OK)
def get_live_portfolio_valuation(
    portfolio_id: str,
    view: str | None = None,
    position: str = "all",
    db: DatabaseService = Depends(get_db_service),
    portfolio: PortfolioService = Depends(get_portfolio_service),
    authenticated: dict = Depends(authorize),
):
        
    if view == "valuation":
        try:
            valuation_data = portfolio.get_portfolio_valuation(portfolio_id, position)
        except Exception as e:
            logger.error(f"The Valuation service failed for user '{portfolio_id}'. {str(e)}")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY, 
                detail="Failed to retrieve real-time external valuation metrics."
            )
        
        if not valuation_data:
            # Fixed Status Code: Use 404 instead of 200 for missing target resources
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, 
                detail=f"No Stocks found in the Portfolio for user '{portfolio_id}'."
            )
        return valuation_data
    
    return db.get_stocks(portfolio_id)
    
@router.get("/{portfolio_id}/stocks/{symbol}", response_model=StockResponse | StockBase, response_model_exclude_unset=True, status_code=status.HTTP_200_OK)
def get_stock(
    portfolio_id: str,
    symbol: str,
    view: str | None = None,
    db: DatabaseService = Depends(get_db_service),
    portfolio: PortfolioService = Depends(get_portfolio_service),
    authenticated: dict = Depends(authorize),
):

    symbol_upper = symbol.upper().strip()
    suffix_msg = f"the Stock '{symbol_upper}' in the Portfolio owned by {portfolio_id}"

    if view == "valuation":
        try:
            live_price = portfolio.get_latest_price(symbol_upper, portfolio_id)
        except HTTPException as e:
            error_msg = f"Live price lookup failed for {suffix_msg}."
            logger.error(error_msg)
            raise HTTPException(
                status_code=e.status_code, 
                detail=error_msg
            )

        if not live_price:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Real-time pricing unavailable for {suffix_msg}."
            )
        return live_price
    
    stock = db.get_stock(symbol_upper, portfolio_id)
    if not stock:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{suffix_msg} not found."
        )

    return stock


@router.post("/{portfolio_id}/stocks", response_model=Stock, status_code=status.HTTP_201_CREATED)
def add_stock_to_portfolio(
    stock: Stock,
    portfolio_id: str,    
    db: DatabaseService = Depends(get_db_service),
    authenticated: dict = Depends(authorize),
   
):

    stock.symbol = stock.symbol.upper().strip()

    existing_stock = db.get_stock(stock.symbol, portfolio_id)

    if existing_stock:
        # Fixed Status Code: 409 Conflict accurately represents resource duplication collisions
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Stock '{stock.symbol}' already exists in the Portfolio for '{portfolio_id}'. Use PUT to modify it."
        )

    db.add_stock(stock, portfolio_id)
    return stock


@router.put("/{portfolio_id}/stocks/{symbol}", response_model=StockUpdateInput, response_model_exclude_unset=True, status_code=status.HTTP_200_OK)
def update_portfolio_stock(
    portfolio_id: str,
    symbol: str,
    update_data: StockUpdateInput,
    db: DatabaseService = Depends(get_db_service),
    # This matches the instance hook cleanly, matching your url parameter injection mapping
    authenticated_user: dict = Depends(authorize),    
):

    symbol_upper = symbol.upper().strip()

    stock = db.get_stock(symbol_upper, portfolio_id)
    if not stock:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"The Stock '{symbol_upper}' does not exist in the Portfolio for '{portfolio_id}'."
        )

    db.update_stock(symbol_upper, portfolio_id, update_data)
    return update_data


@router.delete("/{portfolio_id}/stocks/{symbol}", status_code=status.HTTP_204_NO_CONTENT)
def delete_portfolio_stock(
    portfolio_id: str,
    symbol: str,
    db: DatabaseService = Depends(get_db_service),
    authenticated: dict = Depends(authorize),  
):
        
    symbol_upper = symbol.upper().strip()

    stock = db.get_stock(symbol_upper, portfolio_id)
    if not stock:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"The Stock '{symbol_upper}' does not exist in the Portfolio for '{portfolio_id}'."
        )

    db.delete_stock(symbol_upper, portfolio_id)
    logger.info(f"Successfully deleted Stock '{symbol_upper}' from Portfolio: '{portfolio_id}'.")
    return None

@router.get("/{portfolio_id}/losses", response_model=Dict | None, status_code=status.HTTP_200_OK)
def get_portfolio_losses(
    portfolio_id: str,
    portfolio: PortfolioService = Depends(get_portfolio_service),
    authenticated: dict = Depends(authorize),
):
    
    return portfolio.get_portfolio_losses(portfolio_id)